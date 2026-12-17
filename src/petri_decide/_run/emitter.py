"""Audit emission of the orchestrator: numbering, chaining, sealing, sinks (internal)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from ..audit.chain import AUDIT_FORMAT, AuditHasher
from ..audit.events import RUN_STARTED, AuditEvent, AuditSink
from ..errors import RunError
from ..persistence.formats import writer
from .state import RunState

__all__ = ["AuditEmitter"]


class AuditEmitter:
    """Seal the events of the runs and send them to the audit sinks.

    Args:
        sinks: audit destinations; an error stops the run (*fail-closed*).
        hasher: chaining and fingerprints (HMAC with an audit key).
        clock: seconds since the Unix epoch, for ``ts``.
        config_hash: fingerprint of the configuration, written in every event.
        reserved: ``True`` when checkpoints reserve the ``seq`` numbers (a run never
            emits beyond its reservation).
    """

    def __init__(
        self,
        sinks: Sequence[AuditSink],
        hasher: AuditHasher,
        *,
        clock: Callable[[], float],
        config_hash: str,
        reserved: bool,
    ) -> None:
        self.sinks = tuple(sinks)
        self.hasher = hasher
        self._clock = clock
        self._config_hash = config_hash
        self._reserved = reserved
        self.profile: dict[str, Any] | None = None
        # Lease check of the run (ADR 0003), set by the orchestrator; None: no check.
        self.check_lease: Callable[[str], None] | None = None
        """``production-strict`` profile and the exceptions used, written in run_started."""

    @property
    def unkeyed(self) -> bool:
        """True if events are written without audit key (plain SHA-256 chaining)."""
        return bool(self.sinks) and not self.hasher.keyed

    def emit(self, state: RunState, kind: str, **fields: Any) -> None:
        """Seal an audit event (chaining, optional HMAC) and send it to the destinations."""
        if self.check_lease is not None:  # a worker that lost its run emits nothing more
            self.check_lease(state.run_id)
        if self._reserved and state.seq >= state.seq_reserved:
            # Impossible by construction: each checkpoint reserves a block covering a step.
            raise RunError("audit number reserve exhausted")  # pragma: no cover
        state.seq += 1
        if kind == RUN_STARTED:  # format of the run's events and their writer (ADR 0005)
            fields["extra"] = {
                **fields.get("extra", {}),
                "format": AUDIT_FORMAT,
                "writer": writer(),
                **({"profile": self.profile} if self.profile is not None else {}),
            }
        event = self.hasher.seal(
            AuditEvent(
                run_id=state.run_id,
                seq=state.seq,
                ts=self._clock(),
                kind=kind,
                input_hash=state.input_hash,
                config_hash=self._config_hash,
                **fields,
                prev_hash=state.last_hash,
            )
        )
        state.last_hash = event.hash
        for sink in self.sinks:
            sink.emit(event)

    def close(self) -> None:
        """Close the sinks that can be closed."""
        for sink in self.sinks:
            close = getattr(sink, "close", None)
            if callable(close):
                close()
