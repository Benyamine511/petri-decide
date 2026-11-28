"""Orchestrator: single entry point of the framework.

.. code-block:: python

    orch = Orchestrator("workflow.yaml", executors={"llm": my_executor})
    result = orch.run("Compare les offres A et B.")
    result.final_state, result.path, result.output

At construction, the orchestrator instantiates routers, executors and human policies,
checks that nothing is missing, then **proves** the net (can be disabled with
``require_verified=False``). A run then plays the steps defined by
:mod:`petri_decide.net.engine`, tracing each event and saving a checkpoint after each
step if a store is given.
"""

from __future__ import annotations

import hmac
import itertools
import logging
import secrets
import threading
import time
import uuid
import warnings
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from types import MappingProxyType, TracebackType
from typing import Any

from ._version import __version__
from .audit.chain import DEFAULT_AUDIT_KEY_ENV, UNKEYED, AuditHasher, resolve_audit_key
from .audit.events import (
    DECISION,
    EXECUTION_FAILED,
    EXECUTION_STARTED,
    FIRED,
    HOOK_FAILED,
    HUMAN_REVIEW,
    RUN_FINISHED,
    RUN_RESUMED,
    RUN_STARTED,
    AuditEvent,
    AuditSink,
)
from .config.loader import WorkflowConfig, load_config
from .errors import (
    BudgetExceeded,
    CheckpointError,
    ConfigError,
    EgressBlocked,
    ExecutionError,
    MalformedInput,
    RunError,
    RunLockedError,
    VerificationError,
)
from .execution.builtin import Executor, import_callable
from .execution.egress import (
    PROTECTIVE_DETECTORS,
    EgressGuard,
    guard_wanted,
    outgoing_text,
    sends_to_llm,
)
from .execution.factory import build_executor
from .execution.secrets import Secret
from .execution.task import Outcome, Task
from .human.policies import DEFAULT_REVIEWER, ApproveAll, HumanPolicy, build_policy
from .net.engine import consume, next_step, produce
from .net.model import DecisionSite, Kind, Marking, Transition
from .persistence.codec import decode, encode, executor_models, model_registry, to_json
from .persistence.store import (
    CheckpointStore,
    SupportsClaims,
    SupportsPurge,
    check_run_id,
    locked_message,
    parse_duration,
)
from .routing.detectors import BUILTIN_DETECTORS, Detector
from .routing.factory import build_router
from .routing.gate import NOT_ENABLED, ROUTER_ERROR, Decision, DecisionGate
from .routing.labels import Router, describe_component
from .routing.plugins import build_detector
from .routing.point import FALLBACK
from .verify.explorer import verify_net
from .verify.report import SmokeResult, VerificationReport

__all__ = [
    "BUILTIN_HOOKS",
    "Hook",
    "Orchestrator",
    "Result",
    "normalize_whitespace",
]

Hook = Callable[[Task], None]

# Runs in progress in this process, per checkpoint store (None: without store).
_ACTIVE_RUNS: set[tuple[int | None, str]] = set()
_ACTIVE_RUNS_LOCK = threading.Lock()
_LOG = logging.getLogger(__name__)
_UNKEYED_AUDIT = (
    f"audit without audit key ({DEFAULT_AUDIT_KEY_ENV} not set): the chain is plain SHA-256, "
    "recomputable by anyone who can write the file, and no content fingerprint is written; "
    f"set {DEFAULT_AUDIT_KEY_ENV} to a random key in production (require_audit_key=True "
    "to refuse to start without it)"
)
_STAT_NAMES = (
    "runs",
    "router_errors",
    "execution_failures",
    "hook_failures",
    "egress_blocked",
    "fatal_failures",
)
_CHECKPOINT_FORMAT = "petri-decide/checkpoint@2"
# 0.5.0 format, without signature: still resumable without audit key (or with force=True).
_CHECKPOINT_FORMAT_V1 = "petri-decide/checkpoint@1"


def normalize_whitespace(task: Task) -> None:
    """Provided hook: replaces any run of spaces in the text with a single space.

    Args:
        task: task of the run (its text is modified in place).
    """
    task.text = " ".join(task.text.split())


BUILTIN_HOOKS: dict[str, Hook] = {"normalize_whitespace": normalize_whitespace}


@dataclass(frozen=True)
class Result:
    """Result of a run."""

    run_id: str
    final_state: str | None
    path: tuple[str, ...]
    output: Any
    outputs: Mapping[str, Any]
    data: Mapping[str, Any]
    decisions: tuple[Decision, ...]
    errors: tuple[str, ...]
    fires: int
    calls: int
    provenance: Mapping[str, Any]
    warnings: tuple[str, ...] = ()
    """Points of attention of a finished run (for example: last execution failed)."""

    @property
    def ok(self) -> bool:
        """True if the run reached a terminal place."""
        return self.final_state is not None

    def to_dict(self) -> dict[str, Any]:
        """JSON representation (non-serializable outputs converted to text)."""

        def safe(value: Any) -> Any:
            try:
                return to_json(value)
            except CheckpointError:
                return repr(value)

        return {
            "run_id": self.run_id,
            "final_state": self.final_state,
            "path": list(self.path),
            "output": safe(self.output),
            "outputs": {k: safe(v) for k, v in self.outputs.items()},
            "data": {k: safe(v) for k, v in self.data.items()},
            "decisions": [d.to_dict() for d in self.decisions],
            "errors": list(self.errors),
            "fires": self.fires,
            "calls": self.calls,
            "provenance": dict(self.provenance),
            "warnings": list(self.warnings),
        }


@dataclass
class _RunState:
    """Complete state of a run in progress; this is what is saved as a checkpoint."""

    task: Task
    marking: Marking
    input_hash: str
    path: list[str] = field(default_factory=list)
    decisions: list[Decision] = field(default_factory=list)
    fires: int = 0
    calls: int = 0
    seq: int = 0
    seq_reserved: int = 0
    """Largest ``seq`` covered by the last checkpoint: never reused after resumption."""
    last_hash: str | None = None
    """``hash`` of the last emitted event (audit chaining)."""
    finished: bool = False
    final_state: str | None = None
    last_failure: str | None = None
    """Executor whose last execution failed with no success since (otherwise ``None``)."""

    @property
    def run_id(self) -> str:
        return self.task.run_id


@dataclass(frozen=True)
class _Execution:
    """Outcome of the execution of a batch representative, before validation in the net."""

    representative: Transition
    chosen: str
    output: Any = None
    failed: bool = False
    error_type: str | None = None
    error_message: str | None = None
    calls: int = 0
    latency_ms: float = 0.0
    approved: bool | None = None


class Orchestrator:
    """Run a verified workflow.

    Args:
        config: path of a YAML/JSON file, dictionary, or ``WorkflowConfig``.
        router: one router for all points, or ``{point: router}``; by default, the one
            described by the configuration.
        executors: ``{name: executor}``; they replace those of the configuration.
        human: one policy for all reviewers, or ``{reviewer: policy}``.
        detectors: additional or replacement detectors (``{"pii": f}``).
        hooks: ``(Task) -> None`` hooks referenced by the ``hook`` key of transitions.
        audit: audit destination(s). An audit error stops the run (*fail-closed*). The
            events of each run are always chained (``prev_hash``, ``hash``);
            verification: ``verify_audit`` or ``petri-decide audit-verify``.
        audit_key: audit key (HMAC-SHA256 of fingerprints and chaining). By default, the
            ``audit_key_env`` environment variable if set, otherwise no key (plain
            SHA-256 chaining). The key is never logged.
        audit_key_env: variable read for the audit key (``PETRI_AUDIT_KEY``; ``None``:
            none).
        checkpoints: checkpoint store for resumption after a crash.
        keep_finished_data: if ``False`` (default since 0.5.1), the checkpoint of a
            **finished** run keeps neither the text, nor ``data``, nor the outputs, nor the
            error messages (only the path, the decisions without content and the final
            state); ``resume`` of such a run returns a result without these fields.
            ``True``: 0.5.0 behavior.
        retention: automatic retention of the checkpoints of **finished** runs:
            ``"30d"``, ``"12h"``, a number of seconds or a ``timedelta``. After each run
            (at most once per minute), older finished checkpoints are deleted **in a
            background thread** (0.5.1: the request no longer waits for it); a run in
            progress or interrupted is never touched. Default ``None``: no purge.
            :meth:`purge` runs it synchronously, for an application that schedules it.
        checkpoint_models: additional Pydantic classes that resumption can restore from a
            checkpoint. The ``output_model`` / ``output_type`` classes of the executors
            are allowed automatically; a checkpoint never imports code.
        require_verified: refuse to start if the formal proof fails (default).
        max_workers: maximal parallelism of a batch of independent executors; the
            threads come from **one pool per orchestrator** (0.5.1), created on demand and
            released by :meth:`close`.
        clock: clock (seconds since the Unix epoch) that dates the audit events
            (``ts``); to replace in tests.

    Lifecycle (0.5.1): ``with Orchestrator(...) as orch:`` or :meth:`close` releases the
    thread pool, waits for a background purge and closes the audit sinks.

    Observability (0.5.1): router, execution and hook failures, egress blocks and fatal
    failures are logged on the ``petri_decide`` logger (point or transition, error type,
    ``run_id``; never the content) and counted in :attr:`stats`.
    """

    def __init__(
        self,
        config: str | Path | Mapping[str, Any] | WorkflowConfig,
        *,
        router: Router | Mapping[str, Router] | None = None,
        executors: Mapping[str, Executor] | None = None,
        human: HumanPolicy | Mapping[str, HumanPolicy] | None = None,
        detectors: Mapping[str, Detector] | None = None,
        hooks: Mapping[str, Hook] | None = None,
        audit: AuditSink | Sequence[AuditSink] = (),
        checkpoints: CheckpointStore | None = None,
        checkpoint_models: Iterable[type] = (),
        keep_finished_data: bool = False,
        retention: str | float | timedelta | None = None,
        audit_key: str | Secret | None = None,
        audit_key_env: str | None = DEFAULT_AUDIT_KEY_ENV,
        require_verified: bool = True,
        max_workers: int = 8,
        clock: Callable[[], float] = time.time,
        egress_guard: bool = True,
        egress_exempt: Iterable[str] = (),
        require_audit_key: bool = False,
    ) -> None:
        self.config = config if isinstance(config, WorkflowConfig) else load_config(config)
        self.net = self.config.net
        self._clock = clock
        self._max_workers = max(1, max_workers)
        self._audit: tuple[AuditSink, ...] = (
            (audit,) if isinstance(audit, AuditSink) else tuple(audit)
        )
        self._checkpoints = checkpoints
        self._keep_finished_data = keep_finished_data
        self._retention: float | None = None
        if retention is not None:
            try:
                self._retention = parse_duration(retention)
            except ValueError as exc:
                raise ConfigError(f"retention: {exc}") from None
            if not isinstance(checkpoints, SupportsPurge):
                raise ConfigError(
                    "retention requires a checkpoint store able to purge "
                    "(checkpoints=FileCheckpointStore(...) or MemoryCheckpointStore())"
                )
        self._last_purge = float("-inf")
        self._purge_lock = threading.Lock()
        self._purge_thread: threading.Thread | None = None
        self._pool: ThreadPoolExecutor | None = None
        self._pool_lock = threading.Lock()
        self._closed = False
        self._stats = dict.fromkeys(_STAT_NAMES, 0)
        self._stats_lock = threading.Lock()
        self._hasher = AuditHasher(resolve_audit_key(audit_key, audit_key_env))
        if not self._hasher.keyed:
            if require_audit_key:
                raise ConfigError(
                    f"no audit key (require_audit_key=True): set {DEFAULT_AUDIT_KEY_ENV} or "
                    "audit_key= to a random key"
                )
            if self._audit:
                _LOG.warning("%s", _UNKEYED_AUDIT)
        # Cross-run chain (0.5.1): run_started carries the instance and its run counter.
        self._instance = secrets.token_hex(8)
        self._instance_runs = itertools.count(1)
        self._instance_lock = threading.Lock()
        # Size of the seq block reserved at each checkpoint: at least all the events of a
        # step (at most 4 per transition of the batch: start, failure or review, firing,
        # hook failure) plus end and resumption.
        self._seq_block = 5 * len(self.config.net.transitions) + 4

        self.gates = self._build_gates(router, detectors)
        self.executors = self._build_executors(executors)
        # Classes restorable from a checkpoint: declared or annotated outputs of the
        # executors (automatic registration), plus checkpoint_models.
        self._models = model_registry(
            [
                *(cls for e in self.executors.values() for cls in executor_models(e)),
                *checkpoint_models,
            ]
        )
        self.humans = self._build_humans(human)
        self.hooks = self._build_hooks(hooks)
        self._egress_guard, self._guarded = self._build_egress_guard(egress_guard, egress_exempt)

        self._report: VerificationReport | None = None
        self.verified = False
        if require_verified:
            report = self.verify(smoke=False)
            if not report.ok:
                raise VerificationError(report)
            self.verified = True

        self.provenance: Mapping[str, Any] = MappingProxyType(
            {
                "petri_decide": __version__,
                "config_hash": self.config.fingerprint,
                "verified": self.verified,
                "audit_chain": self._hasher.algorithm,
                "routers": {name: describe_component(g.router) for name, g in self.gates.items()},
                "conformal": {
                    name: g.point.conformal.fingerprint
                    for name, g in self.gates.items()
                    if g.point.conformal is not None
                },
                "executors": {name: describe_component(e) for name, e in self.executors.items()},
            }
        )

    # -- observability and lifecycle (0.5.1) --------------------------------------

    @property
    def stats(self) -> Mapping[str, int]:
        """Counters since construction (read-only snapshot, 0.5.1, RevueCode M5).

        ``runs`` (started), ``router_errors``, ``execution_failures`` (including egress
        blocks and failing reviewers), ``hook_failures``, ``egress_blocked`` and
        ``fatal_failures`` (failures without ``on_failure`` that stopped a run).
        """
        with self._stats_lock:
            return MappingProxyType(dict(self._stats))

    def _count(self, name: str) -> None:
        with self._stats_lock:
            self._stats[name] += 1

    @property
    def implicit_reviewers(self) -> frozenset[str]:
        """Reviewers approved automatically for lack of a configured policy (0.5.1, m9)."""
        return frozenset(self._implicit_reviewers)

    def _batch_pool(self) -> ThreadPoolExecutor:
        """Thread pool shared by the batch steps of every run (0.5.1, RevueCode m3)."""
        with self._pool_lock:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(
                    max_workers=self._max_workers, thread_name_prefix="petri-batch"
                )
            return self._pool

    def close(self) -> None:
        """Release the thread pool, wait for a background purge, close the audit sinks.

        Idempotent. A later ``run`` recreates the pool on demand (the provided sinks
        reopen their file or connection), but the usual pattern is
        ``with Orchestrator(...) as orch:``.
        """
        with self._pool_lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=True)
        with self._purge_lock:
            purging, self._purge_thread = self._purge_thread, None
        if purging is not None:
            purging.join()
        if self._closed:
            return
        self._closed = True
        for sink in self._audit:
            close = getattr(sink, "close", None)
            if callable(close):
                close()

    def __enter__(self) -> Orchestrator:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    # -- construction -----------------------------------------------------------

    def _build_gates(
        self, router: Router | Mapping[str, Router] | None, detectors: Mapping[str, Detector] | None
    ) -> dict[str, DecisionGate]:
        """One gate per point: router given in Python, otherwise the configuration's.

        Detectors: built-in, then declared in the configuration, then given in Python
        (take precedence).
        """
        points = {p.name: p for p in self.config.points}
        if isinstance(router, Mapping):
            unknown = sorted(set(router) - set(points))
            if unknown:
                raise ConfigError(f"router: unknown decision point(s) {unknown}")
            provided: dict[str, Router] = dict(router)
        elif router is not None:
            provided = dict.fromkeys(points, router)
        else:
            provided = {}
        provided_detectors = dict(detectors or {})
        # Custom detectors declared in the configuration: imported only if they are not
        # provided by the Python API (which takes precedence, as for executors).
        declared = {
            name: build_detector(name, spec, self.config.base_dir)
            for name, spec in self.config.detectors.items()
            if name not in provided_detectors
        }
        registry = {**BUILTIN_DETECTORS, **declared, **provided_detectors}
        gates: dict[str, DecisionGate] = {}
        for name, point in points.items():
            chosen = provided.get(name) or build_router(point, self.config.base_dir)
            if not isinstance(chosen, Router):
                raise ConfigError(f"router of point {name!r}: probabilities() method missing")
            gates[name] = DecisionGate(point, chosen, registry)
        return gates

    def _build_egress_guard(
        self, enabled: bool, exempt: Iterable[str]
    ) -> tuple[EgressGuard, frozenset[str]]:
        """Egress guard (0.5.1): protective detectors and guarded LLM executors.

        Protective detectors: those used by a constraint of their point, plus ``pii`` and
        ``gliner-entities`` wherever they are declared (see :mod:`.execution.egress`).
        """
        exempt = frozenset(exempt) if not isinstance(exempt, str) else frozenset({exempt})
        unknown = sorted(exempt - set(self.executors))
        if unknown:
            raise ConfigError(f"egress_exempt: unknown executor(s) {unknown}")
        detectors: dict[str, Detector] = {}
        for gate in self.gates.values():
            protective = {c.when for c in gate.point.constraints} | PROTECTIVE_DETECTORS
            for name, detector in gate.detectors.items():
                if name in protective:
                    detectors.setdefault(name, detector)
        guarded = frozenset(
            name
            for name, executor in self.executors.items()
            if enabled and name not in exempt and sends_to_llm(executor) and guard_wanted(executor)
        )
        return EgressGuard(detectors), guarded

    def _egress_warnings(self) -> tuple[str, ...]:
        """``verify`` warnings on the paths to LLM executors (0.5.1)."""
        warnings: list[str] = []
        llm = {name for name, e in self.executors.items() if sends_to_llm(e)}
        for name in sorted(llm - self._guarded):
            warnings.append(
                f"executor {name!r}: LLM executor without egress guard "
                "(egress_guard: false, egress_exempt or Orchestrator(egress_guard=False)): "
                "personal data reaching it is sent to the model"
            )
        if llm and self._guarded and not self._egress_guard:
            warnings.append(
                "egress guard: no protective detector declared (pii, gliner-entities or a "
                "detector used by a constraint): nothing is checked before the LLM executors"
            )
        for gate in self.gates.values():
            point = gate.point
            used = {c.when for c in point.constraints}
            for detector in point.detectors:
                if detector not in used:
                    warnings.append(
                        f"point {point.name!r}: detector {detector!r} raises a flag but no "
                        "constraint uses it: flagged inputs are routed like the others "
                        "(only the egress guard stops them before an LLM executor)"
                    )
            for kind, transition in (("fallback", point.fallback), ("error", point.error)):
                if transition is None:
                    continue
                reached = sorted(self._executors_reachable(transition) & llm)
                if reached:
                    warnings.append(
                        f"point {point.name!r}: the {kind} transition {transition!r} can reach "
                        f"the LLM executor(s) {reached} without the label constraints "
                        "(only the egress guard protects this path)"
                    )
        return tuple(warnings)

    def _executors_reachable(self, start: str) -> set[str]:
        """Executors of the transitions reachable after ``start`` (over-approximation)."""
        transitions = self.net.transitions
        places = set(transitions[start].post)
        seen = {start}
        changed = True
        while changed:
            changed = False
            for transition in transitions.values():
                if transition.name not in seen and places & set(transition.pre):
                    seen.add(transition.name)
                    places |= set(transition.post)
                    changed = True
        return {t.executor for n in seen if (t := transitions[n]).executor is not None}

    def _build_executors(self, executors: Mapping[str, Executor] | None) -> dict[str, Executor]:
        """Executors of the net: given in Python, otherwise built from the configuration."""
        provided = dict(executors or {})
        needed = self.config.executor_names
        unused = sorted(set(provided) - needed)
        if unused:
            raise ConfigError(f"executors: executor(s) given but not referenced {unused}")
        built: dict[str, Executor] = {}
        for name in sorted(needed):
            if name in provided:
                if not callable(provided[name]):
                    raise ConfigError(f"executors.{name}: a callable is expected")
                built[name] = provided[name]
            elif name in self.config.executors:
                built[name] = build_executor(
                    name, self.config.executors[name], self.config.base_dir
                )
            else:
                raise ConfigError(f"executors.{name}: referenced by the net but not defined")
        return built

    def _build_humans(
        self, human: HumanPolicy | Mapping[str, HumanPolicy] | None
    ) -> dict[str, HumanPolicy]:
        """Review policies per reviewer; a named reviewer without policy is refused."""
        reviewers = self.config.reviewers
        if isinstance(human, Mapping):
            unknown = sorted(set(human) - reviewers)
            if unknown:
                raise ConfigError(f"human: unknown reviewer(s) {unknown}")
            provided: dict[str, HumanPolicy] = dict(human)
        elif human is not None:
            provided = dict.fromkeys(reviewers, human)
        else:
            provided = {}
        policies: dict[str, HumanPolicy] = {}
        self._implicit_reviewers: set[str] = set()
        for reviewer in sorted(reviewers):
            if reviewer in provided:
                policies[reviewer] = provided[reviewer]
            elif reviewer in self.config.humans:
                policies[reviewer] = build_policy(reviewer, self.config.humans[reviewer])
            elif reviewer == DEFAULT_REVIEWER:
                policies[reviewer] = ApproveAll()
                self._implicit_reviewers.add(reviewer)
            else:
                # No silent approval for a named reviewer.
                raise ConfigError(f"humans.{reviewer}: missing policy for this reviewer")
        return policies

    def _build_hooks(self, hooks: Mapping[str, Hook] | None) -> dict[str, Hook]:
        """Hooks of the transitions: given in Python, built-in or ``module:function``."""
        provided = {**BUILTIN_HOOKS, **(hooks or {})}
        resolved: dict[str, Hook] = {}
        for name in sorted(self.config.hooks):
            if name in provided:
                resolved[name] = provided[name]
            elif ":" in name:
                resolved[name] = import_callable(name, self.config.base_dir)
            else:
                raise ConfigError(f"unknown hook {name!r} (built-in: {', '.join(BUILTIN_HOOKS)})")
        return resolved

    # -- verification and trial ------------------------------------------------------

    def verify(self, *, smoke: bool = True) -> VerificationReport:
        """Formal proof of the net, plus the control examples of each point."""
        if self._report is None:
            report = verify_net(self.net)
            extra = (
                self._reviewer_warnings()
                + self._length_warnings()
                + self._egress_warnings()
                + ((_UNKEYED_AUDIT,) if self._audit and not self._hasher.keyed else ())
            )
            self._report = replace(report, warnings=report.warnings + extra)
        if not smoke:
            return self._report
        results: list[SmokeResult] = []
        for name, gate in self.gates.items():
            for example in gate.point.examples:
                decision = gate.decide(example.text)
                got = decision.label or (
                    FALLBACK if decision.transition == gate.point.fallback else "error"
                )
                results.append(
                    SmokeResult(name, example.text, example.expect, got, got == example.expect)
                )
        return replace(self._report, smoke=tuple(results))

    def _length_warnings(self) -> tuple[str, ...]:
        """``verify`` warnings for GLiNER points that accept long inputs (0.5.0)."""
        found = (gate.point.long_input_warning() for gate in self.gates.values())
        return tuple(warning for warning in found if warning is not None)

    def _reviewer_warnings(self) -> tuple[str, ...]:
        """``verify`` warnings for each reviewer in automatic approval."""
        warnings = []
        for name, policy in sorted(self.humans.items()):
            if not isinstance(policy, ApproveAll):
                continue
            origin = (
                "default policy, for lack of configuration"
                if name in self._implicit_reviewers
                else "approve_all"
            )
            warnings.append(
                f"reviewer {name!r}: automatically approves every review ({origin}); "
                "this is not a human review. Configure humans."
                f"{name} (interactive, reject_if_matches...) or Orchestrator(human=...)"
            )
        return tuple(warnings)

    def decide(self, text: str, point: str | None = None) -> Decision:
        """Decision of a point (the first one by default) without executing anything.

        Example:
            >>> import petri_decide
            >>> workflow = petri_decide.load(petri_decide.example_config())
            >>> decision = workflow.decide("Compare les offres A et B")
            >>> decision.label, decision.transition, decision.reason
            ('complexe', 'route_llm', 'confident')
        """
        if not self.gates:
            raise ConfigError("no decision point configured")
        name = point or next(iter(self.gates))
        if name not in self.gates:
            raise ConfigError(f"unknown decision point {name!r}")
        return self.gates[name].decide(text)

    # -- execution -------------------------------------------------------------------

    def run(
        self, text: str, *, data: Mapping[str, Any] | None = None, run_id: str | None = None
    ) -> Result:
        """Run a complete run for ``text`` (``data``: optional business data)."""
        if not isinstance(text, str):
            raise TypeError("text must be a string")
        run_id = check_run_id(run_id or uuid.uuid4().hex)
        with self._claim(run_id):
            result = self._run(run_id, text, data)
        self._apply_retention()
        return result

    def _apply_retention(self) -> None:
        """Start the purge of old finished checkpoints in the background (``retention``).

        At most once a minute and one purge at a time; the request thread does not wait
        for it (0.5.1, RevueCode m5).
        """
        if self._retention is None or not isinstance(self._checkpoints, SupportsPurge):
            return
        with self._purge_lock:
            now = time.monotonic()
            if now - self._last_purge < min(60.0, self._retention):
                return
            if self._purge_thread is not None and self._purge_thread.is_alive():
                return
            self._last_purge = now
            self._purge_thread = threading.Thread(
                target=self._purge_quietly, name="petri-retention", daemon=True
            )
            self._purge_thread.start()

    def _purge_quietly(self) -> None:
        try:
            self.purge()
        except Exception as exc:  # noqa: BLE001 (retention must never make a run fail)
            _LOG.warning("retention: cannot purge the checkpoints (%s)", type(exc).__name__)
            warnings.warn(
                f"retention: cannot purge the checkpoints ({type(exc).__name__}: {exc})",
                RuntimeWarning,
                stacklevel=2,
            )

    def purge(self) -> list[str]:
        """Purge now the finished checkpoints older than ``retention``; their ``run_id``.

        Synchronous (0.5.1), for an application that schedules the retention itself.
        Without ``retention``, nothing is purged.
        """
        if self._retention is None or not isinstance(self._checkpoints, SupportsPurge):
            return []
        return list(self._checkpoints.purge(self._retention, finished_only=True))

    def _run(self, run_id: str, text: str, data: Mapping[str, Any] | None) -> Result:
        """Start a new run: first checkpoint (claim), ``run_started``, loop."""
        if self._checkpoints is not None and self._checkpoints.load(run_id) is not None:
            raise CheckpointError(f"run {run_id!r} already saved: use resume()")
        state = _RunState(
            task=Task(run_id=run_id, text=text, data=dict(data or {})),
            marking=self.net.initial_marking(),
            input_hash=self._hasher.text(text) if self._hasher.keyed else UNKEYED,
        )
        # The first checkpoint (seq reservation) precedes any event: if saving fails,
        # nothing was emitted and the same run_id can be run again.
        self._save(state)
        self._count("runs")
        with self._instance_lock:
            number = next(self._instance_runs)
        self._emit(state, RUN_STARTED, extra={"instance": self._instance, "instance_seq": number})
        self._save(state)
        return self._loop(state)

    def run_many(
        self,
        items: Iterable[str | Mapping[str, Any]],
        *,
        concurrency: int = 4,
        return_exceptions: bool = False,
    ) -> list[Result | Exception]:
        """Run several runs in parallel, in the order of the inputs.

        Each input is a text or ``{"text": ..., "data": {...}, "run_id": ...}``. With
        ``return_exceptions=True``, an error is returned in its place instead of raised.
        ``items`` is consumed lazily (0.5.1): at most ``2 × concurrency`` inputs are in
        flight, so a large generator is not materialized.
        """

        def one(item: str | Mapping[str, Any]) -> Result | Exception:
            try:
                if isinstance(item, str):
                    return self.run(item)
                return self.run(str(item["text"]), data=item.get("data"), run_id=item.get("run_id"))
            except Exception as exc:
                if return_exceptions:
                    return exc
                raise

        width = max(1, concurrency)
        results: list[Result | Exception] = []
        with ThreadPoolExecutor(max_workers=width, thread_name_prefix="petri-run") as pool:
            pending: deque[Future[Result | Exception]] = deque()
            try:
                for item in items:
                    pending.append(pool.submit(one, item))
                    if len(pending) >= 2 * width:
                        results.append(pending.popleft().result())
                while pending:
                    results.append(pending.popleft().result())
            finally:
                for future in pending:
                    future.cancel()
        return results

    def resume(self, run_id: str, *, force: bool = False) -> Result:
        """Resume an interrupted run from its last checkpoint.

        The step in progress at the time of the interruption is replayed (*at least
        once*). ``force=True`` accepts a checkpoint created with a different configuration.
        """
        if self._checkpoints is None:
            raise CheckpointError("no checkpoint store configured")
        with self._claim(check_run_id(run_id)):
            result = self._resume(run_id, force)
        self._apply_retention()
        return result

    @contextmanager
    def _claim(self, run_id: str) -> Iterator[None]:
        """Claim ``run_id`` during the run.

        A second simultaneous execution fails (``RunLockedError``) before any processing.
        """
        store = self._checkpoints
        key = (None if store is None else id(store), run_id)
        with _ACTIVE_RUNS_LOCK:
            if key in _ACTIVE_RUNS:
                raise RunLockedError(locked_message(run_id, "in this process"))
            _ACTIVE_RUNS.add(key)
        try:
            claims = store if isinstance(store, SupportsClaims) else None
            if claims is not None:
                claims.claim(run_id)
            try:
                yield
            finally:
                if claims is not None:
                    claims.release(run_id)
        finally:
            with _ACTIVE_RUNS_LOCK:
                _ACTIVE_RUNS.discard(key)

    def _resume(self, run_id: str, force: bool) -> Result:
        """Resume a run from its checkpoint (configuration and audit key checked)."""
        if self._checkpoints is None:  # checked by resume(); kept under python -O
            raise CheckpointError("resume requires a checkpoint store (checkpoints=...)")
        saved = self._checkpoints.load(run_id)
        if saved is None:
            raise CheckpointError(f"unknown run {run_id!r}")
        if saved.get("format") not in (_CHECKPOINT_FORMAT, _CHECKPOINT_FORMAT_V1):
            raise CheckpointError("unknown checkpoint format")
        self._check_audit_key(saved)
        self._check_integrity(saved, force)
        if saved["config_hash"] != self.config.fingerprint and not force:
            raise CheckpointError(
                "the configuration changed since this checkpoint (force=True to override)"
            )
        state = self._restore(saved)
        if state.finished:
            return self._result(state)
        # Events may have been emitted after this checkpoint (up to seq_reserved): start
        # beyond it, and the first emit saves a new reservation.
        state.seq = state.seq_reserved
        self._save(state)  # new reservation before emitting anything
        self._emit(state, RUN_RESUMED)
        return self._loop(state)

    # -- loop --------------------------------------------------------------------

    def _loop(self, state: _RunState) -> Result:
        """Play the steps until nothing is enabled, then close the run.

        A checkpoint is written after each step. An invalid final marking raises
        :class:`RunError`.
        """
        while True:
            step = next_step(self.net, state.marking)
            if step is None:
                break
            size = len(step.batch) or 1
            if state.fires + size > self.net.max_fires:
                raise RunError(f"max_fires ({self.net.max_fires}) reached: net not verified?")
            if step.site is not None:
                self._decide_step(state, step.site)
            else:
                self._batch_step(state, step.batch)
            self._save(state)

        if not self.net.is_final(state.marking):
            left = {p: n for p, n in state.marking.items() if n and p not in self.net.resources}
            raise RunError(f"run stuck, tokens left: {left} (net not verified?)")
        state.finished = True
        state.final_state = self.net.final_state(state.marking)
        self._emit(
            state,
            RUN_FINISHED,
            final_state=state.final_state,
            calls=state.calls,
            extra={"last_execution_failed": state.last_failure} if state.last_failure else {},
        )
        self._save(state)
        return self._result(state)

    def _decide_step(self, state: _RunState, site: DecisionSite) -> None:
        """Decision step: the gate chooses the route, the ``decision`` event is emitted.

        A failing router sends to the fallback (reason ``router_error``); a malformed input
        without ``error`` transition raises :class:`MalformedInput`.
        """
        gate = self.gates[site.name]
        point = gate.point
        value = state.task.text if point.field is None else state.task.data.get(point.field)
        routed = value if isinstance(value, str) else repr(value)
        failure: Exception | None = None
        # HMAC fingerprint with a key (no dictionary attack); none without (0.5.1, M5),
        # computed once and handed to the gate (S7: no throw-away SHA-256).
        content_hash = self._hasher.fingerprint_text(routed) or ""
        try:
            # With ``field``, the request text is checked by the detectors too (0.5.1, E2).
            also = () if point.field is None else (state.task.text,)
            decision = gate.decide(value, also_check=also, content_hash=content_hash)
        except MalformedInput:
            raise  # no error transition: reported by verify
        except Exception as exc:  # noqa: BLE001 (failing or out-of-contract router: fallback, traced)
            failure = exc
            decision = Decision.fallback(point.name, point.fallback, ROUTER_ERROR)
            state.task.errors.append(f"{point.name}: router: {type(exc).__name__}: {exc}")
            self._count("router_errors")
            _LOG.warning(
                "run %s: point %s: router failed (%s), routed to the fallback %s",
                state.run_id,
                point.name,
                type(exc).__name__,
                point.fallback,
                exc_info=_LOG.isEnabledFor(logging.DEBUG),
            )
        decision = replace(decision, content_hash=content_hash)
        transition = self.net.transitions[decision.transition]
        if not self.net.enabled(state.marking, transition):
            decision = decision.redirected(point.fallback, NOT_ENABLED)
            transition = self.net.transitions[point.fallback]
        state.decisions.append(decision)
        self._emit(
            state,
            DECISION,
            point=point.name,
            transition=transition.name,
            label=decision.label,
            score=decision.score,
            reason=decision.reason,
            flags=decision.flags,
            content_hash=decision.content_hash or None,
            error_type=None if failure is None else type(failure).__name__,
            error_hash=None if failure is None else self._hasher.fingerprint_text(str(failure)),
        )
        state.marking = consume(state.marking, transition.pre)
        self._commit(state, _Execution(transition, transition.name))

    def _batch_step(self, state: _RunState, batch: tuple[Transition, ...]) -> None:
        """Execution step: trace, play the batch, then apply the outcomes in order.

        Each call start is traced before the call; a batch of several independent
        executors is played in parallel.
        """
        for representative in batch:
            state.marking = consume(state.marking, representative.pre)
        budgets = self._allocate_calls(state, batch)
        # "No processing without trace": the start of each execution (executor or
        # reviewer) is traced BEFORE the call; if the audit fails, nothing is executed.
        for transition, budget in zip(batch, budgets, strict=True):
            if self._will_call(transition, budget):
                self._emit(
                    state,
                    EXECUTION_STARTED,
                    transition=transition.name,
                    extra={
                        "kind": str(transition.kind),
                        **(
                            {"budget": budget}
                            if transition.kind is Kind.EXECUTE
                            else {"reviewer": transition.reviewer}
                        ),
                    },
                )
        if len(batch) == 1:
            outcomes = [self._play(state, batch[0], budgets[0])]
        else:  # only independent executors: parallel execution, on the shared pool (m3)
            pool = self._batch_pool()
            futures = [
                pool.submit(self._play, state, t, b) for t, b in zip(batch, budgets, strict=True)
            ]
            outcomes = [future.result() for future in futures]
        fatal = [o for o in outcomes if o.failed and not o.representative.on_failure]
        if fatal:
            # 0.5.1 (RevueCode M6): every execution of the batch really ran: the successes
            # are committed (traced, hooks run) and each fatal failure is traced BEFORE the
            # run stops. No checkpoint is written: resume replays the step (at least once).
            for outcome in outcomes:
                if any(outcome is f for f in fatal):
                    self._trace_failure(state, outcome, fatal=True)
                else:
                    self._commit(state, outcome)
            first = fatal[0]
            self._count("fatal_failures")
            _LOG.error(
                "run %s: %s failed without on_failure (%s): run stopped",
                state.run_id,
                first.representative.name,
                first.error_type,
            )
            raise RunError(
                f"{first.representative.name}: failure without on_failure ({first.error_type})"
            )
        for outcome in outcomes:
            self._commit(state, outcome)

    @staticmethod
    def _will_call(transition: Transition, budget: int) -> bool:
        """True if playing the transition calls external code (executor, reviewer)."""
        if transition.kind is Kind.APPROVE:
            return True
        return transition.kind is Kind.EXECUTE and not (budget == 0 and transition.max_calls > 0)

    def _allocate_calls(self, state: _RunState, batch: tuple[Transition, ...]) -> list[int]:
        """Call budget of each execution of the batch.

        The transition's ``max_calls``, within what remains of ``net.max_calls`` (in the
        order of the batch).
        """
        remaining = None if self.net.max_calls is None else self.net.max_calls - state.calls
        budgets: list[int] = []
        for transition in batch:
            budget = transition.max_calls if transition.kind is Kind.EXECUTE else 0
            if remaining is not None:
                budget = max(0, min(budget, remaining))
                remaining -= budget
            budgets.append(budget)
        return budgets

    def _play(self, state: _RunState, transition: Transition, budget: int) -> _Execution:
        """Play a batch representative; does not modify the state (runnable in parallel)."""
        if transition.kind is Kind.APPROVE:
            view, _ = state.task.view(transition.name, 0)
            if transition.reviewer is None or transition.reject is None:  # loader invariant
                raise RunError(f"{transition.name}: review without reviewer or reject")
            try:
                approved = bool(self.humans[transition.reviewer](view))
            except Exception as exc:  # noqa: BLE001 (traced failure, see M6)
                return _Execution(
                    transition,
                    transition.on_failure or transition.name,
                    failed=True,
                    error_type=type(exc).__name__,
                    error_message=f"reviewer {transition.reviewer!r}: {exc}",
                )
            return _Execution(
                transition, transition.name if approved else transition.reject, approved=approved
            )
        if transition.kind is not Kind.EXECUTE:
            return _Execution(transition, transition.name)

        if transition.executor is None:  # loader invariant, kept under python -O
            raise RunError(f"{transition.name}: execution without executor")
        if budget == 0 and transition.max_calls > 0:  # run budget exhausted: no call
            return _Execution(
                transition,
                transition.on_failure or transition.name,
                failed=True,
                error_type=BudgetExceeded.__name__,
                error_message=(
                    f"run call budget exhausted (net.max_calls = {self.net.max_calls}): "
                    "executor not called"
                ),
            )
        executor = self.executors[transition.executor]
        view, counter = state.task.view(transition.name, budget)
        if transition.executor in self._guarded:
            flags = self._egress_guard(outgoing_text(executor, view))
            if flags:
                self._count("egress_blocked")
                _LOG.warning(
                    "run %s: %s: egress guard blocked the call to the LLM executor %s "
                    "(flags %s); nothing was sent",
                    state.run_id,
                    transition.name,
                    transition.executor,
                    ",".join(flags),
                )
                return _Execution(
                    transition,
                    transition.on_failure or transition.name,
                    failed=True,
                    error_type=EgressBlocked.__name__,
                    error_message=(
                        f"egress guard: flag(s) {list(flags)} raised on the content for the "
                        f"LLM executor {transition.executor!r}: nothing was sent"
                    ),
                )
        started = time.perf_counter()
        try:
            output = executor(view)
            if isinstance(output, Outcome):
                if output.name not in transition.outcomes:
                    raise ExecutionError(f"outcome {output.name!r} not declared in outcomes")
                chosen, output = transition.outcomes[output.name], output.output
            else:
                chosen = transition.name
            return _Execution(
                transition,
                chosen,
                output=output,
                calls=counter.used,
                latency_ms=(time.perf_counter() - started) * 1000,
            )
        except Exception as exc:  # noqa: BLE001 (the net decides what comes next via on_failure)
            return _Execution(
                transition,
                transition.on_failure or transition.name,
                failed=True,
                error_type=type(exc).__name__,
                error_message=str(exc),
                calls=counter.used,
                latency_ms=(time.perf_counter() - started) * 1000,
            )

    def _trace_failure(self, state: _RunState, outcome: _Execution, *, fatal: bool = False) -> None:
        """Record a failed execution: task error, ``execution_failed`` event, log, counter."""
        name = outcome.representative.name
        state.last_failure = name
        state.task.errors.append(f"{name}: {outcome.error_type}: {outcome.error_message}")
        self._count("execution_failures")
        _LOG.warning(
            "run %s: %s failed (%s)%s",
            state.run_id,
            name,
            outcome.error_type,
            "" if fatal else f", continuing with {outcome.chosen}",
        )
        self._emit(
            state,
            EXECUTION_FAILED,
            transition=name,
            error_type=outcome.error_type,
            error_hash=self._hasher.fingerprint_text(outcome.error_message or ""),
            calls=outcome.calls,
            latency_ms=outcome.latency_ms,
            extra={"fatal": True} if fatal else {},
        )

    def _commit(self, state: _RunState, outcome: _Execution) -> None:
        """Apply an outcome to the net and the task, trace, then run the hook."""
        chosen = self.net.transitions[outcome.chosen]
        representative = outcome.representative
        state.marking = produce(state.marking, chosen.post)
        state.path.append(chosen.name)
        state.fires += 1
        state.calls += outcome.calls
        task = state.task
        if outcome.failed:
            self._trace_failure(state, outcome)
        elif representative.kind is Kind.EXECUTE:
            state.last_failure = None
            task.output = outcome.output
            task.outputs[representative.name] = outcome.output
            if representative.store:
                task.data[representative.store] = outcome.output
        if outcome.approved is not None:
            self._emit(
                state,
                HUMAN_REVIEW,
                transition=representative.name,
                reason="approved" if outcome.approved else "rejected",
                extra={"reviewer": representative.reviewer},
            )
        output_hash = None
        unhashable: dict[str, Any] = {}
        if representative.kind is Kind.EXECUTE and not outcome.failed:
            try:
                output_hash = self._hasher.fingerprint_value(outcome.output)
            except TypeError:  # output without canonical form: reported, no fake hash
                unhashable = {"output_unhashable": type(outcome.output).__name__}
        self._emit(
            state,
            FIRED,
            transition=chosen.name,
            output_hash=output_hash,
            calls=outcome.calls if representative.kind is Kind.EXECUTE else None,
            latency_ms=outcome.latency_ms if representative.kind is Kind.EXECUTE else None,
            extra={
                "kind": str(chosen.kind),
                **({"from": representative.name} if chosen is not representative else {}),
                **unhashable,
            },
        )
        if self.net.max_calls is not None and state.calls > self.net.max_calls:
            # An executor made more calls than its budget (counted afterwards): the run is
            # stopped before any new call.
            raise RunError(
                f"net.max_calls ({self.net.max_calls}) exceeded: {state.calls} calls "
                f"({outcome.calls} of them by {representative.name}, beyond its budget)"
            )
        if chosen.hook:
            try:
                self.hooks[chosen.hook](task)
            except Exception as exc:  # noqa: BLE001 (hook: the run continues, the failure is traced)
                task.errors.append(
                    f"{chosen.name}: hook {chosen.hook}: {type(exc).__name__}: {exc}"
                )
                self._count("hook_failures")
                _LOG.warning(
                    "run %s: %s: hook %s failed (%s), the run continues",
                    state.run_id,
                    chosen.name,
                    chosen.hook,
                    type(exc).__name__,
                )
                self._emit(
                    state,
                    HOOK_FAILED,
                    transition=chosen.name,
                    error_type=type(exc).__name__,
                    error_hash=self._hasher.fingerprint_text(str(exc)),
                    extra={"hook": chosen.hook},
                )

    # -- audit, checkpoints, result --------------------------------------------------

    def _emit(self, state: _RunState, kind: str, **fields: Any) -> None:
        """Seal an audit event (chaining, optional HMAC) and send it to the destinations."""
        if self._checkpoints is not None and state.seq >= state.seq_reserved:
            # Impossible by construction: each checkpoint reserves a block covering a step.
            raise RunError("audit number reserve exhausted")  # pragma: no cover
        state.seq += 1
        event = self._hasher.seal(
            AuditEvent(
                run_id=state.run_id,
                seq=state.seq,
                ts=self._clock(),
                kind=kind,
                input_hash=state.input_hash,
                config_hash=self.config.fingerprint,
                **fields,
                prev_hash=state.last_hash,
            )
        )
        state.last_hash = event.hash
        for sink in self._audit:
            sink.emit(event)

    def _save(self, state: _RunState) -> None:
        """Write the run's checkpoint (nothing without store) and reserve a block of ``seq``."""
        if self._checkpoints is None:
            return
        # Each checkpoint reserves a block of seq covering at least a complete step.
        state.seq_reserved = max(state.seq_reserved, state.seq + self._seq_block)
        task = state.task
        redact = state.finished and not self._keep_finished_data
        if redact:  # raw data not kept once the run is finished
            task = Task(run_id=task.run_id, text="")
        checkpoint: dict[str, Any] = {
            "format": _CHECKPOINT_FORMAT,
            "petri_decide": __version__,
            "config_hash": self.config.fingerprint,
            "run_id": state.run_id,
            "marking": dict(state.marking),
            "text": task.text,
            "data": encode(task.data, models=self._models),
            "output": encode(task.output, models=self._models),
            "outputs": encode(task.outputs, models=self._models),
            "errors": list(task.errors),
            "path": list(state.path),
            "decisions": [d.to_dict() for d in state.decisions],
            "fires": state.fires,
            "calls": state.calls,
            "seq": state.seq,
            "seq_reserved": max(state.seq_reserved, state.seq),
            "last_hash": state.last_hash,
            "audit_chain": self._hasher.algorithm,
            "audit_key_id": self._hasher.key_id,
            "input_hash": state.input_hash,
            "finished": state.finished,
            "final_state": state.final_state,
            "last_failure": state.last_failure,
            "text_hash": self._hasher.text(task.text),
            **({"redacted": True} if redact else {}),
        }
        checkpoint["mac"] = self._hasher.checkpoint_mac(checkpoint)
        self._checkpoints.save(state.run_id, checkpoint)

    def _check_integrity(self, saved: Mapping[str, Any], force: bool) -> None:
        """Refuse an altered checkpoint (0.5.1, SecOps M3).

        The text must match its fingerprint, and the whole checkpoint its ``mac``: HMAC
        with the audit key (an attacker without the key cannot forge it), plain SHA-256
        without key (detects corruption and naive edits only). A 0.5.0 checkpoint (no
        signature) is resumed without key, or with ``force=True``.
        """
        if saved.get("format") == _CHECKPOINT_FORMAT_V1:
            if self._hasher.keyed and not force:
                raise CheckpointError(
                    "checkpoint without signature (petri-decide 0.5.0 format): its integrity "
                    "cannot be checked; resume it with force=True if you trust its storage"
                )
            return
        if not saved.get("redacted"):
            expected = saved.get("text_hash")
            if (
                not isinstance(expected, str)
                or self._hasher.text(str(saved.get("text"))) != expected
            ):
                raise CheckpointError(
                    "the checkpoint text does not match its fingerprint (input_hash / "
                    "text_hash): checkpoint altered, resumption refused"
                )
        mac = saved.get("mac")
        if not isinstance(mac, str) or not hmac.compare_digest(
            mac, self._hasher.checkpoint_mac(saved)
        ):
            raise CheckpointError(
                "invalid checkpoint signature (mac): checkpoint altered, or signed with "
                "another audit key; resumption refused"
            )

    def _check_audit_key(self, saved: Mapping[str, Any]) -> None:
        """Refuse to extend an audit chain with another key (unverifiable afterwards)."""
        if "audit_chain" not in saved:  # 0.3.0 checkpoint: no chaining to extend
            return
        before, now = saved.get("audit_key_id"), self._hasher.key_id
        if before == now:
            return
        if now is None:
            hint = (
                "this run was started with an audit key, but none is configured: "
                f"set the same key ({DEFAULT_AUDIT_KEY_ENV} or audit_key=) before resuming"
            )
        elif before is None:
            hint = (
                "this run was started without an audit key: resume it without a key "
                f"({DEFAULT_AUDIT_KEY_ENV} not set, or audit_key_env=None)"
            )
        else:
            hint = "this run was started with another audit key: resume it with the same key"
        raise CheckpointError(hint)

    def _restore(self, saved: Mapping[str, Any]) -> _RunState:
        """Rebuild the state of a run from a checkpoint (``CheckpointError`` if incomplete)."""
        try:
            decisions = [
                Decision(
                    point=d["point"],
                    transition=d["transition"],
                    label=d["label"],
                    score=d["score"],
                    reason=d["reason"],
                    probabilities=dict(d["probabilities"]),
                    flags=tuple(d["flags"]),
                    prediction_set=tuple(d["prediction_set"])
                    if d.get("prediction_set") is not None
                    else None,
                    content_hash=d["content_hash"],
                )
                for d in saved["decisions"]
            ]
            marking = {p: int(saved["marking"].get(p, 0)) for p in self.net.places}
            task = Task(
                run_id=str(saved["run_id"]),
                text=str(saved["text"]),
                data=dict(decode(saved["data"], models=self._models)),
                output=decode(saved["output"], models=self._models),
                outputs=dict(decode(saved["outputs"], models=self._models)),
                errors=[str(e) for e in saved["errors"]],
            )
            return _RunState(
                task=task,
                marking=marking,
                input_hash=str(saved["input_hash"]),
                path=[str(p) for p in saved["path"]],
                decisions=decisions,
                fires=int(saved["fires"]),
                calls=int(saved["calls"]),
                seq=int(saved["seq"]),
                # 0.3.0 checkpoint (without reservation): at most one step of events may have
                # been emitted after the save; skip a block so that nothing is reused.
                seq_reserved=int(saved.get("seq_reserved", int(saved["seq"]) + self._seq_block)),
                last_hash=saved.get("last_hash"),
                finished=bool(saved["finished"]),
                final_state=saved.get("final_state"),
                last_failure=saved.get("last_failure"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise CheckpointError(f"checkpoint incomplet ({type(exc).__name__}: {exc})") from None

    def _result(self, state: _RunState) -> Result:
        """Public result (:class:`Result`) of a run state."""
        task = state.task
        return Result(
            run_id=state.run_id,
            final_state=state.final_state,
            path=tuple(state.path),
            output=task.output,
            outputs=MappingProxyType(dict(task.outputs)),
            data=MappingProxyType(dict(task.data)),
            decisions=tuple(state.decisions),
            errors=tuple(task.errors),
            fires=state.fires,
            calls=state.calls,
            provenance=self.provenance,
            warnings=self._run_warnings(state),
        )

    @staticmethod
    def _run_warnings(state: _RunState) -> tuple[str, ...]:
        """Abandonment warning after failure, if the last execution failed."""
        if not (state.finished and state.last_failure):
            return ()
        return (
            f"run finished in {state.final_state!r} although the last execution of "
            f"{state.last_failure} failed (abandonment after failure): no output replaces "
            "it, check result.errors",
        )
