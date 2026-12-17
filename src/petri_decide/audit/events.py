"""Audit events.

An event **never** contains a request text or a model output: only names (transitions,
labels), scores, reasons and fingerprints (SHA-256, or HMAC-SHA256 with an audit key).
The events of a run are chained (``prev_hash``, ``hash``): see
:mod:`petri_decide.audit.chain`. The ``input_hash`` of the original request is repeated
in every event: the whole trace is thus tied to the request, even after a fan-in that
routes another content (``content_hash``).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "DECISION",
    "EFFECT",
    "EXECUTION_FAILED",
    "EXECUTION_STARTED",
    "FIRED",
    "HOOK_FAILED",
    "HUMAN_REVIEW",
    "RUN_FINISHED",
    "RUN_RESUMED",
    "RUN_STARTED",
    "AuditEvent",
    "AuditSink",
]

RUN_STARTED = "run_started"
RUN_RESUMED = "run_resumed"
DECISION = "decision"
FIRED = "fired"
EXECUTION_STARTED = "execution_started"
EXECUTION_FAILED = "execution_failed"
HUMAN_REVIEW = "human_review"
RUN_FINISHED = "run_finished"
HOOK_FAILED = "hook_failed"
EFFECT = "effect"
"""Transitions of the external effects of an execution (ADR 0004): key fingerprint,
states, lease token, attempt, error type, human resolution; never a value."""


@dataclass(frozen=True)
class AuditEvent:
    """An event of a run's trace."""

    run_id: str
    seq: int
    ts: float
    kind: str
    input_hash: str
    config_hash: str
    transition: str | None = None
    point: str | None = None
    label: str | None = None
    score: float | None = None
    reason: str | None = None
    flags: tuple[str, ...] = ()
    content_hash: str | None = None
    output_hash: str | None = None
    error_type: str | None = None
    error_hash: str | None = None
    latency_ms: float | None = None
    calls: int | None = None
    final_state: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    key_id: str | None = None
    """Non-secret identifier of the audit key that signed the event (0.6.0, key rotation:
    ``verify_audit(keys=[old, new])``); absent without key."""
    prev_hash: str | None = None
    """Fingerprint (``hash``) of the previous event of the same run; absent for the first."""
    hash: str | None = None
    """Chaining fingerprint of this event (see ``petri_decide.audit.chain``)."""

    def to_dict(self) -> dict[str, Any]:
        """JSON representation, without the empty fields."""
        data = asdict(self)
        data["flags"] = list(self.flags)
        return {k: v for k, v in data.items() if v not in (None, [], {})}


@runtime_checkable
class AuditSink(Protocol):
    """Destination of the audit events (file, database, OpenTelemetry...)."""

    def emit(self, event: AuditEvent) -> None:
        """Record an event. An exception interrupts the run (*fail-closed* audit)."""
        ...
