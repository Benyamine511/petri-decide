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

import itertools
import logging
import secrets
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from types import MappingProxyType, TracebackType
from typing import Any

from ._deprecated import ORCHESTRATOR_MOVED, moved
from ._run.assembly import (
    build_egress_guard,
    build_executors,
    build_gates,
    build_hooks,
    build_humans,
    build_output_guard,
    egress_warnings,
    length_warnings,
    output_guard_warnings,
    reviewer_warnings,
    supply_chain_warnings,
)
from ._run.batch import BatchRunner, check_data
from ._run.checkpoints import CheckpointManager, check_retention, legacy_force
from ._run.emitter import AuditEmitter
from ._run.state import Counters, Execution, RunState
from ._version import __version__
from .audit.chain import DEFAULT_AUDIT_KEY_ENV, UNKEYED, AuditHasher, resolve_audit_key
from .audit.events import DECISION, RUN_FINISHED, RUN_RESUMED, RUN_STARTED, AuditSink
from .config.loader import WorkflowConfig, load_config
from .errors import CheckpointError, ConfigError, MalformedInput, RunError, VerificationError
from .execution.builtin import Executor
from .execution.secrets import Secret
from .execution.task import Task
from .human.policies import HumanPolicy
from .net.engine import consume, next_step
from .net.model import DecisionSite
from .persistence.codec import executor_models, model_registry, to_json
from .persistence.coordination import DEFAULT_LEASE_TTL, RunCoordinator
from .persistence.store import CheckpointStore, check_run_id
from .profiles import StrictProfile, concurrency_findings, strict_findings
from .routing.detectors import Detector
from .routing.gate import NOT_ENABLED, ROUTER_ERROR, Decision
from .routing.labels import Router, describe_component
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

_LOG = logging.getLogger(__name__)
_UNKEYED_AUDIT = (
    f"audit without audit key ({DEFAULT_AUDIT_KEY_ENV} not set): the chain is plain SHA-256, "
    "recomputable by anyone who can write the file, and no content fingerprint is written; "
    f"set {DEFAULT_AUDIT_KEY_ENV} to a random key in production (require_audit_key=True "
    "to refuse to start without it)"
)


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
        keep_finished_data: if ``False`` (default since 0.6.0), the checkpoint of a
            **finished** run keeps neither the text, nor ``data``, nor the outputs, nor the
            error messages (only the path, the decisions without content and the final
            state); ``resume`` of such a run returns a result without these fields.
            ``True``: 0.5.0 behavior.
        retention: automatic retention of the checkpoints of **finished** runs:
            ``"30d"``, ``"12h"``, a number of seconds or a ``timedelta``. After each run
            (at most once per minute), older finished checkpoints are deleted **in a
            background thread** (0.6.0: the request no longer waits for it); a run in
            progress or interrupted is never touched. Default ``None``: no purge.
            :meth:`purge` runs it synchronously, for an application that schedules it.
        checkpoint_models: additional Pydantic classes that resumption can restore from a
            checkpoint. The ``output_model`` / ``output_type`` classes of the executors
            are allowed automatically; a checkpoint never imports code.
        require_verified: refuse to start if the formal proof fails (default).
        max_workers: maximal parallelism of a batch of independent executors; the
            threads come from **one pool per orchestrator** (0.6.0), created on demand and
            released by :meth:`close`.
        clock: clock (seconds since the Unix epoch) that dates the audit events
            (``ts``); to replace in tests.
        profile: ``"production-strict"`` refuses to start with a disabled or weak
            protection (ADR 0006, :mod:`petri_decide.profiles`); ``None``: configuration's.
        strict_exceptions: ``{check: justification}`` relaxing named checks of the
            profile, recorded in provenance and audit; ``None``: the configuration's.
        coordinator: run coordinator (ADR 0003): leases with a TTL, fencing tokens and
            generations, so that a worker whose lease expired never overwrites a newer
            state (:class:`~petri_decide.persistence.FileRunCoordinator`: processes of
            one host). ``None``: the store's run lock, as in 0.8.1.
        lease_ttl: time to live of a run's lease in seconds (renewed every third).

    Lifecycle (0.6.0): ``with Orchestrator(...) as orch:`` or :meth:`close` releases the
    thread pool, waits for a background purge and closes the audit sinks.

    Observability (0.6.0): router, execution and hook failures, egress blocks and fatal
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
        profile: str | None = None,
        strict_exceptions: Mapping[str, str] | None = None,
        coordinator: RunCoordinator | None = None,
        lease_ttl: float = DEFAULT_LEASE_TTL,
    ) -> None:
        self.config = config if isinstance(config, WorkflowConfig) else load_config(config)
        self.net = self.config.net
        self.profile = StrictProfile(profile, strict_exceptions, self.config)
        sinks = (audit,) if isinstance(audit, AuditSink) else tuple(audit)
        retention_seconds = check_retention(retention, checkpoints)
        self._counters = Counters()
        hasher = AuditHasher(resolve_audit_key(audit_key, audit_key_env))
        if not hasher.keyed:
            if require_audit_key:
                raise ConfigError(
                    f"no audit key (require_audit_key=True): set {DEFAULT_AUDIT_KEY_ENV} or "
                    "audit_key= to a random key"
                )
            if sinks:
                _LOG.warning("%s", _UNKEYED_AUDIT)
        self._hasher = hasher
        self._emitter = AuditEmitter(
            sinks,
            hasher,
            clock=clock,
            config_hash=self.config.fingerprint,
            reserved=checkpoints is not None,
        )
        self._closed = False
        # Cross-run chain (0.6.0): run_started carries the instance and its run counter.
        self._instance = secrets.token_hex(8)
        self._instance_runs = itertools.count(1)
        self._instance_lock = threading.Lock()

        self.gates = build_gates(self.config, router, detectors)
        self.executors = build_executors(self.config, executors)
        self.humans, self._implicit_reviewers = build_humans(self.config, human)
        self.hooks = build_hooks(self.config, hooks, BUILTIN_HOOKS)
        self._egress_guard, self._guarded = build_egress_guard(
            self.gates, self.executors, egress_guard, egress_exempt
        )
        # seq block reserved per checkpoint: a whole step (at most 4 events per transition
        # of the batch: start, failure or review, firing, hook failure), end, resumption.
        self._checkpointing = CheckpointManager(
            checkpoints,
            hasher,
            self.config,
            # Restorable classes: declared/annotated executor outputs, checkpoint_models.
            models=model_registry(
                [
                    *(cls for e in self.executors.values() for cls in executor_models(e)),
                    *checkpoint_models,
                ]
            ),
            seq_block=5 * len(self.net.transitions) + 4,
            keep_finished_data=keep_finished_data,
            retention=retention_seconds,
            audit=sinks,
            strict=self.profile.strict,
            coordinator=coordinator,
            lease_ttl=lease_ttl,
        )
        self._emitter.check_lease = self._checkpointing.check
        self._runner = BatchRunner(
            self.net,
            executors=self.executors,
            humans=self.humans,
            hooks=self.hooks,
            egress_guard=self._egress_guard,
            guarded=self._guarded,
            emitter=self._emitter,
            counters=self._counters,
            max_workers=max_workers,
            output_guard=build_output_guard(self.config, self.gates, detectors),
            keeper=self._checkpointing.keeper,
        )
        if self.profile.strict:  # the default profile computes nothing (unchanged)
            self.profile.enforce(
                strict_findings(self, sinks, checkpoints, max_workers, require_verified)
            )
        self._emitter.profile = self.profile.audit_record()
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
                "audit_chain": hasher.algorithm,
                "routers": {name: describe_component(g.router) for name, g in self.gates.items()},
                "conformal": {
                    name: g.point.conformal.fingerprint
                    for name, g in self.gates.items()
                    if g.point.conformal is not None
                },
                "executors": {name: describe_component(e) for name, e in self.executors.items()},
                **self.profile.provenance(),
            }
        )

    # -- observability and lifecycle (0.6.0) --------------------------------------

    @property
    def stats(self) -> Mapping[str, int]:
        """Counters since construction (read-only snapshot, 0.6.0, RevueCode M5).

        ``runs``, ``router_errors``, ``execution_failures`` (egress and output blocks,
        failing reviewers included), ``hook_failures``, ``egress_blocked``,
        ``fatal_failures``, ``output_redacted``, ``output_review``, ``batch_pool_*`` (0.7.0).
        """
        return self._counters.snapshot()

    @property
    def implicit_reviewers(self) -> frozenset[str]:
        """Reviewers approved automatically for lack of a configured policy (0.6.0, m9)."""
        return self._implicit_reviewers

    def close(self) -> None:
        """Release the thread pool, wait for a background purge, close the audit sinks.

        Idempotent. A later ``run`` recreates the pool on demand (the provided sinks
        reopen their file or connection), but the usual pattern is
        ``with Orchestrator(...) as orch:``.
        """
        self._runner.close()
        self._checkpointing.close()
        if self._closed:
            return
        self._closed = True
        self._emitter.close()

    def __enter__(self) -> Orchestrator:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    # -- verification and trial ------------------------------------------------------

    def verify(self, *, smoke: bool = True) -> VerificationReport:
        """Formal proof of the net, plus the control examples of each point."""
        if self._report is None:
            report = verify_net(self.net)
            extra = (
                reviewer_warnings(self.humans, self._implicit_reviewers)
                + length_warnings(self.gates)
                + egress_warnings(
                    self.net, self.gates, self.executors, self._egress_guard, self._guarded
                )
                + supply_chain_warnings(self.gates)
                + output_guard_warnings(self.config)
                + ((_UNKEYED_AUDIT,) if self._emitter.unkeyed else ())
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
        # HMAC with a key, "" without: no unsalted SHA-256 (second round, RevueCode RC-N5).
        content_hash = self._hasher.fingerprint_text(text if isinstance(text, str) else repr(text))
        return self.gates[name].decide(text, content_hash=content_hash or "")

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

    def purge(self) -> list[str]:
        """Purge now the finished checkpoints older than ``retention``; their ``run_id``.

        Synchronous (0.6.0), for an application that schedules the retention itself.
        Without ``retention``, nothing is purged.
        """
        return self._checkpointing.purge()

    def migrate_checkpoints(
        self,
        run_ids: Iterable[str] | None = None,
        *,
        accept_unsigned: bool = False,
        allow_unchecked: bool = False,
    ) -> list[str]:
        """Rewrite 0.8.1 checkpoints in the current format, checked as for :meth:`resume`.

        The JSON Lines audit is required (``allow_unchecked=True`` to skip it); an earlier
        copy of a run is left as is and reported (``StaleCheckpointError``).
        """
        return self._checkpointing.migrate_all(
            run_ids, accept_unsigned=accept_unsigned, allow_unchecked=allow_unchecked
        )

    def _apply_retention(self) -> None:
        self._checkpointing.apply_retention()

    def _claim(self, run_id: str) -> AbstractContextManager[None]:
        return self._checkpointing.claim(run_id)

    def _emit(self, state: RunState, kind: str, **fields: Any) -> None:
        self._emitter.emit(state, kind, **fields)

    def _save(self, state: RunState) -> None:
        self._checkpointing.save(state)

    def _run(self, run_id: str, text: str, data: Mapping[str, Any] | None) -> Result:
        """Start a new run: first checkpoint (claim), ``run_started``, loop."""
        if self._checkpointing.exists(run_id):
            raise CheckpointError(f"run {run_id!r} already saved: use resume()")
        state = RunState(
            task=Task(run_id=run_id, text=text, data=check_data(data or {})),  # depth, 0.8.1
            marking=self.net.initial_marking(),
            input_hash=self._hasher.text(text) if self._hasher.keyed else UNKEYED,
        )
        # The first checkpoint (seq reservation) precedes any event: if saving fails,
        # nothing was emitted and the same run_id can be run again.
        self._save(state)
        self._counters.count("runs")
        with self._instance_lock:  # emitted in instance_seq order (verify_audit, SecOps N6)
            extra = {"instance": self._instance, "instance_seq": next(self._instance_runs)}
            self._emit(state, RUN_STARTED, extra=extra)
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
        ``items`` is consumed lazily (0.6.0): at most ``2 × concurrency`` inputs are in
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

        if self.profile.strict:
            self.profile.enforce(concurrency_findings("concurrency", concurrency))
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

    def resume(
        self,
        run_id: str,
        *,
        force_config: bool = False,
        accept_unsigned: bool = False,
        force: bool | None = None,
    ) -> Result:
        """Resume an interrupted run from its last checkpoint.

        The step in progress at the time of the interruption is replayed (*at least
        once*).

        Args:
            run_id: identifier of the run.
            force_config: accept a checkpoint created with a different configuration.
            accept_unsigned: accept an unsigned 0.5.0 checkpoint, only without audit key.
            force: deprecated alias of ``force_config`` (no longer accepts it unsigned).
        """
        force_config = legacy_force(force, force_config)
        if self._checkpointing.store is None:
            raise CheckpointError("no checkpoint store configured")
        with self._claim(check_run_id(run_id)):
            result = self._resume(run_id, force_config, accept_unsigned)
        self._apply_retention()
        return result

    def _resume(self, run_id: str, force_config: bool, accept_unsigned: bool) -> Result:
        """Resume a run from its checkpoint (configuration and audit key checked)."""
        state = self._checkpointing.load(
            run_id, force_config=force_config, accept_unsigned=accept_unsigned
        )
        if state.finished:
            return self._result(state)
        loaded = state.generation  # signed in run_resumed, checked by verify_audit
        # Events may follow this checkpoint up to seq_reserved: start beyond it.
        state.seq = state.seq_reserved
        self._save(state)  # new reservation before emitting anything
        self._emit(state, RUN_RESUMED, extra={"checkpoint_generation": loaded})
        return self._loop(state)

    # -- loop --------------------------------------------------------------------

    def _loop(self, state: RunState) -> Result:
        """Play the steps until nothing is enabled, then close the run.

        A checkpoint is written after each step. An invalid final marking raises
        :class:`RunError`.
        """
        while True:
            step = next_step(self.net, state.marking)
            if step is None:
                break
            size = len(step.batch) or 1
            self._checkpointing.check(state.run_id)  # lease lost: no further step
            if state.fires + size > self.net.max_fires:
                raise RunError(f"max_fires ({self.net.max_fires}) reached: net not verified?")
            if step.site is not None:
                self._decide_step(state, step.site)
            else:
                self._runner.batch_step(state, step.batch)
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

    def _decide_step(self, state: RunState, site: DecisionSite) -> None:
        """Decision step: the gate chooses the route, the ``decision`` event is emitted.

        A failing router sends to the fallback (reason ``router_error``); a malformed input
        without ``error`` transition raises :class:`MalformedInput`.
        """
        gate = self.gates[site.name]
        point = gate.point
        value = state.task.text if point.field is None else state.task.data.get(point.field)
        routed = value if isinstance(value, str) else repr(value)
        failure: Exception | None = None
        # HMAC fingerprint with a key (no dictionary attack); none without (0.6.0, M5),
        # computed once and handed to the gate (S7: no throw-away SHA-256).
        content_hash = self._hasher.fingerprint_text(routed) or ""
        try:
            # With ``field``, the request text is checked by the detectors too (0.6.0, E2).
            also = () if point.field is None else (state.task.text,)
            decision = gate.decide(value, also_check=also, content_hash=content_hash)
        except MalformedInput:
            raise  # no error transition: reported by verify
        except Exception as exc:  # noqa: BLE001 (failing or out-of-contract router: fallback, traced)
            failure = exc
            decision = Decision.fallback(point.name, point.fallback, ROUTER_ERROR)
            state.task.errors.append(f"{point.name}: router: {type(exc).__name__}: {exc}")
            self._counters.count("router_errors")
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
        self._runner.commit(state, Execution(transition, transition.name))

    def _result(self, state: RunState) -> Result:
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
            warnings=state.abandonment_warnings(),
        )


__getattr__ = moved(__name__, ORCHESTRATOR_MOVED)  # 0.5.0 names (RevueCode RC-N4)
