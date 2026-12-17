"""``production-strict`` profile: refuse to start with a disabled or weak protection (ADR 0006).

Opt-in, with ``profile: production-strict`` in the configuration or
``Orchestrator(profile="production-strict")``; the default profile changes nothing.
Each check below has a stable name (:data:`~petri_decide.config.profile.STRICT_CHECKS`).
At construction, the orchestrator gathers **all** the failing checks and raises one
:class:`~petri_decide.errors.StrictProfileError` listing them, each with what to change.
The only way to start despite a failing check is a named exception with a justification
(``strict_exceptions: {check: justification}``); the exceptions that were actually used
are written in :attr:`Orchestrator.provenance` and in the ``run_started`` audit event.

``petri-decide doctor`` reports the checks that depend on the configuration and the
environment (``doctor --profile production-strict`` for a workflow not yet declared
strict); those on the runtime objects (audit destinations, checkpoint store,
parallelism) are made by the orchestrator at startup.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from ._run.assembly import supply_chain_warnings
from .audit.chain import DEFAULT_AUDIT_KEY_ENV
from .audit.events import AuditSink
from .audit.history import SupportsHistory
from .audit.sinks import MemoryAuditSink
from .config.loader import WorkflowConfig
from .config.profile import PRODUCTION_STRICT, parse_profile
from .effects.stores import EffectStore, MemoryEffectStore
from .errors import StrictProfileError
from .execution.builtin import EchoExecutor, Executor
from .execution.egress import declared_local, sends_to_llm
from .execution.idempotency import Idempotent
from .human.policies import ApproveAll, HumanPolicy
from .persistence.coordination import StoreClaimCoordinator
from .persistence.store import CheckpointStore, MemoryCheckpointStore, SupportsFreshness
from .routing.gate import DecisionGate
from .routing.keyword import KeywordRouter

__all__ = [
    "STRICT_MAX_WORKERS",
    "StrictFinding",
    "StrictProfile",
    "concurrency_findings",
    "pinned_model",
    "runtime_findings",
    "strict_findings",
    "workflow_findings",
]

STRICT_MAX_WORKERS = 64
"""Ceiling of ``max_workers`` and of the ``run_many`` concurrency under the profile."""

# Model names whose version cannot move: snapshot date (gpt-4o-2024-08-06,
# claude-3-5-sonnet-20241022), numbered revision (gemini-1.5-pro-002, gpt-4-0613) or
# content digest (name@sha256:<64 hex>).
_PINNED = re.compile(r"(?:[-@_:](?:\d{4}-\d{2}-\d{2}|\d{8}|\d{3,4})|@sha256:[0-9a-f]{64})$")


@dataclass(frozen=True)
class StrictFinding:
    """A failing check of the profile: its name and what to change."""

    code: str
    message: str

    def __str__(self) -> str:
        return f"[{self.code}] {self.message}"


def pinned_model(name: str) -> bool:
    """True if a model name designates a version that cannot move (snapshot or digest)."""
    return bool(_PINNED.search(name))


def _model_name(executor: Executor) -> str | None:
    for attribute in ("model", "model_name"):
        value = getattr(executor, attribute, None)
        if isinstance(value, str):
            return value
    return None


def _max_tokens(executor: Executor) -> Any:
    settings = getattr(executor, "model_settings", None)
    if isinstance(settings, Mapping) and settings.get("max_tokens") is not None:
        return settings["max_tokens"]
    return getattr(executor, "max_tokens", None)


def _executor_findings(executors: Mapping[str, Executor]) -> list[StrictFinding]:
    found: list[StrictFinding] = []
    for name, executor in sorted(executors.items()):
        if not sends_to_llm(executor):
            continue
        if getattr(executor, "timeout", None) is None:
            found.append(
                StrictFinding(
                    "executor_without_timeout",
                    f"executor {name!r} sends to a model without a deadline: set timeout "
                    "(seconds, for example timeout: 60)",
                )
            )
        if _max_tokens(executor) is None:
            found.append(
                StrictFinding(
                    "unbounded_response",
                    f"executor {name!r}: the size of the model response is not bounded: set "
                    "max_tokens (for example max_tokens: 1024)",
                )
            )
        model = _model_name(executor)
        if model is None or not pinned_model(model):
            shown = "a model object" if model is None else f"model {model!r}"
            found.append(
                StrictFinding(
                    "unpinned_model",
                    f"executor {name!r}: {shown} without a pinned version: name a dated "
                    "snapshot (gpt-4o-2024-08-06), a numbered revision (gemini-1.5-pro-002) "
                    "or a digest (name@sha256:...)",
                )
            )
    return found


def _output_findings(config: WorkflowConfig) -> list[StrictFinding]:
    root = config.output_guard["policy"] if config.output_guard is not None else None
    found: list[StrictFinding] = []
    for transition in sorted(config.net.transitions.values(), key=lambda t: t.name):
        if transition.executor is None:
            continue
        policy = transition.output_policy or root
        if policy is None or policy == "allow":
            state = "not inspected" if policy is None else "allowed by policy allow"
            found.append(
                StrictFinding(
                    "no_output_guard",
                    f"transition {transition.name!r}: executor output {state}: declare "
                    "output_guard: {policy: block} (or redact / review)",
                )
            )
    return found


def _routing_findings(gates: Mapping[str, DecisionGate]) -> list[StrictFinding]:
    found = [
        StrictFinding("unverified_supply_chain", message + " (or verify its file: sha256)")
        for message in supply_chain_warnings(gates)
    ]
    for name, gate in sorted(gates.items()):
        # A keyword router is a set of rules, not a model: no calibration required.
        kind = gate.point.router.get("type", "keyword")
        if not isinstance(gate.router, KeywordRouter) and gate.point.conformal is None:
            found.append(
                StrictFinding(
                    "uncalibrated_routing",
                    f"point {name!r}: router {kind!r} without conformal calibration: run "
                    "petri-decide calibrate --conformal and set conformal: <file>",
                )
            )
    return found


def effect_findings(executors: Mapping[str, Executor]) -> list[StrictFinding]:
    """Failing check ``effect_without_lifecycle`` for the :class:`Idempotent` executors.

    Refused: a receipt store (an unknown outcome takes ``on_failure``, with neither
    reconciliation nor human review), an in-memory effect store (lost with the
    process) and ``on_unknown="retry"`` (an unknown outcome sent again blindly). An
    effect store without a reconciler is accepted: its unknown outcomes go to the
    human review queue (ADR 0004). Executors not wrapped in :class:`Idempotent` are not
    known to have an external effect and are not checked.
    """
    found: list[StrictFinding] = []
    for name, executor in sorted(executors.items()):
        if not isinstance(executor, Idempotent):
            continue
        store = executor.store
        if not isinstance(store, EffectStore):
            found.append(
                StrictFinding(
                    "effect_without_lifecycle",
                    f"executor {name!r}: Idempotent with a receipt store: an unknown outcome "
                    "is neither reconciled nor reviewed; use an effect store "
                    "(FileEffectStore) and, if the provider can be asked, a reconciler",
                )
            )
        elif isinstance(store, MemoryEffectStore):
            found.append(
                StrictFinding(
                    "effect_without_lifecycle",
                    f"executor {name!r}: effect records kept in memory are lost with the "
                    "process: use FileEffectStore",
                )
            )
        if executor.on_unknown == "retry":
            found.append(
                StrictFinding(
                    "effect_without_lifecycle",
                    f"executor {name!r}: on_unknown='retry' sends an unknown outcome again "
                    "blindly: use on_unknown='fail' with a reconciler or human review",
                )
            )
    return found


def workflow_findings(
    config: WorkflowConfig,
    gates: Mapping[str, DecisionGate],
    executors: Mapping[str, Executor],
    humans: Mapping[str, HumanPolicy],
    guarded: frozenset[str],
    *,
    keyed: bool,
    verified: bool,
) -> list[StrictFinding]:
    """Failing checks that depend on the workflow, its components and the audit key."""
    found: list[StrictFinding] = []
    if not keyed:
        found.append(
            StrictFinding(
                "unsigned_audit",
                f"no audit key: audit chain and checkpoints are not signed; set "
                f"{DEFAULT_AUDIT_KEY_ENV} (or audit_key=) to a random key of at least 32 "
                "characters",
            )
        )
    for name, policy in sorted(humans.items()):
        if isinstance(policy, ApproveAll):
            found.append(
                StrictFinding(
                    "approve_all_reviewer",
                    f"reviewer {name!r} approves every review automatically: configure "
                    "humans (interactive, reject_if_matches...) or Orchestrator(human=...)",
                )
            )
    found += _output_findings(config)
    found += _executor_findings(executors)
    found += effect_findings(executors)
    found += _routing_findings(gates)
    for name in sorted(set(executors) - guarded):
        executor = executors[name]
        if not isinstance(executor, EchoExecutor) and not declared_local(executor):
            found.append(
                StrictFinding(
                    "pii_destination_without_policy",
                    f"executor {name!r} is not covered by the egress guard: remove "
                    "egress_guard: false / egress_exempt, or declare sends_to_llm = False if "
                    "it never sends its input to a model",
                )
            )
    if config.net.max_calls is None and any(sends_to_llm(e) for e in executors.values()):
        found.append(
            StrictFinding(
                "no_call_budget",
                "no budget of model calls per run: set net.max_calls (proven by verify)",
            )
        )
    if not verified:
        found.append(
            StrictFinding(
                "unverified_net",
                "the formal proof of the net is disabled: keep require_verified=True",
            )
        )
    return found


def runtime_findings(
    sinks: Sequence[AuditSink], checkpoints: CheckpointStore | None, max_workers: int
) -> list[StrictFinding]:
    """Failing checks on the audit destinations, the checkpoint store and parallelism."""
    found: list[StrictFinding] = []
    if not sinks:
        found.append(
            StrictFinding(
                "no_audit",
                "no audit destination: pass audit=JsonlAuditSink(...) or DbApiAuditSink(...) "
                "(CLI: --audit FILE)",
            )
        )
    if any(isinstance(sink, MemoryAuditSink) for sink in sinks):
        found.append(
            StrictFinding(
                "memory_storage",
                "MemoryAuditSink keeps the audit in memory only: use JsonlAuditSink or "
                "DbApiAuditSink",
            )
        )
    blind = sorted(
        {
            type(sink).__name__
            for sink in sinks
            if not isinstance(sink, (SupportsHistory, MemoryAuditSink))
        }
    )
    if blind:
        found.append(
            StrictFinding(
                "audit_without_history",
                f"audit destination(s) {', '.join(blind)} cannot answer the run history "
                "query read at resumption and migration (an earlier checkpoint would not be "
                "refused): use JsonlAuditSink or DbApiAuditSink, or implement run_history "
                "(see docs/persistence.md); a mere copy of a JsonlAuditSink or DbApiAuditSink "
                "also configured can be waived with a justified strict_exceptions entry",
            )
        )
    if checkpoints is None:
        found.append(
            StrictFinding(
                "no_durable_checkpoints",
                "no checkpoint store: a crash loses the runs in progress; pass "
                "checkpoints=FileCheckpointStore(DIR) (CLI: --checkpoints DIR)",
            )
        )
    elif isinstance(checkpoints, MemoryCheckpointStore):
        found.append(
            StrictFinding(
                "memory_storage",
                "MemoryCheckpointStore does not survive the process: use "
                "FileCheckpointStore(DIR) or a durable store",
            )
        )
    elif not isinstance(checkpoints, SupportsFreshness):
        found.append(
            StrictFinding(
                "checkpoint_store_without_freshness",
                f"checkpoint store {type(checkpoints).__name__} does not keep freshness "
                "records: implement save_freshness / load_freshness (see docs/persistence.md)",
            )
        )
    found += concurrency_findings("max_workers", max_workers)
    return found


def concurrency_findings(where: str, value: int) -> list[StrictFinding]:
    """Failing check when a parallelism exceeds :data:`STRICT_MAX_WORKERS`."""
    if value <= STRICT_MAX_WORKERS:
        return []
    return [
        StrictFinding(
            "unbounded_concurrency",
            f"{where}={value} exceeds the ceiling of the profile ({STRICT_MAX_WORKERS}): lower it",
        )
    ]


def strict_findings(
    orchestrator: Any,
    sinks: Sequence[AuditSink],
    checkpoints: CheckpointStore | None,
    max_workers: int,
    verified: bool,
) -> list[StrictFinding]:
    """All the failing checks of an assembled orchestrator (called by its constructor)."""
    return (
        workflow_findings(
            orchestrator.config,
            orchestrator.gates,
            orchestrator.executors,
            orchestrator.humans,
            orchestrator._guarded,
            keyed=orchestrator._hasher.keyed,
            verified=verified,
        )
        + runtime_findings(sinks, checkpoints, max_workers)
        + coordinator_findings(checkpoints, orchestrator._checkpointing.coordinator)
    )


def coordinator_findings(
    checkpoints: CheckpointStore | None, coordinator: Any
) -> list[StrictFinding]:
    """A checkpoint store needs a run coordinator under the profile (ADR 0003).

    Resumption needs a durable store under the profile, and resumption, ``run_many``
    and several processes are exactly where two workers can meet on one run. The store's
    run lock alone has no lease expiry (a hung worker keeps the run forever) and no
    fencing (a custom store may not lock at all): the profile asks for a coordinator.
    """
    if checkpoints is None or (
        coordinator is not None and not isinstance(coordinator, StoreClaimCoordinator)
    ):
        return []
    return [
        StrictFinding(
            "checkpoints_without_coordinator",
            "checkpoints without a run coordinator: a worker whose run was taken over is "
            "not fenced off and a hung worker holds its run forever; pass "
            "coordinator=FileRunCoordinator(DIR) (processes of one host, local disk; see "
            "docs/persistence.md)",
        )
    ]


class StrictProfile:
    """Profile of an orchestrator: name, exceptions, and the checks they waived.

    Args:
        profile: ``"default"``, ``"production-strict"`` or ``None`` (the configuration's).
        exceptions: ``{check: justification}`` or ``None`` (the configuration's).
        config: loaded configuration (keys ``profile`` and ``strict_exceptions``).
    """

    def __init__(
        self,
        profile: str | None,
        exceptions: Mapping[str, str] | None,
        config: WorkflowConfig,
    ) -> None:
        name = config.profile if profile is None else profile
        if exceptions is None and name == config.profile:
            exceptions = config.strict_exceptions
        where = "configuration" if profile is None and exceptions is None else "Orchestrator"
        self.name, self.exceptions = parse_profile(name, exceptions, where)
        self.waived: Mapping[str, str] = MappingProxyType({})

    @property
    def strict(self) -> bool:
        """True for the ``production-strict`` profile."""
        return self.name == PRODUCTION_STRICT

    def enforce(self, findings: Sequence[StrictFinding]) -> None:
        """Raise :class:`StrictProfileError` for the findings not covered by an exception.

        Called by the orchestrator under the ``production-strict`` profile only.
        """
        refused = [f for f in findings if f.code not in self.exceptions]
        used = {f.code for f in findings if f.code in self.exceptions}
        self.waived = MappingProxyType(
            {**self.waived, **{code: self.exceptions[code] for code in sorted(used)}}
        )
        if refused:
            raise StrictProfileError(refused)

    def provenance(self) -> dict[str, Any]:
        """Provenance entries (empty for the default profile: provenance unchanged)."""
        if not self.strict:
            return {}
        return {"profile": self.name, "strict_exceptions": dict(self.waived)}

    def audit_record(self) -> dict[str, Any] | None:
        """``run_started`` extra: profile and the exceptions used; ``None`` by default."""
        if not self.strict:
            return None
        return {"name": self.name, "exceptions": dict(self.waived)}
