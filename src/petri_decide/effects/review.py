"""Human review of effects with an unknown outcome (roadmap point 6, ADR 0004).

The review queue is the set of ESCALATED records of an effect store: escalating is one
atomic write of the record, so an effect can never be escalated without being in the
queue, nor queued twice. :class:`ReviewQueue` lists them, resolves one (the effect
succeeded, failed, may be sent again, or was compensated) and summarizes the open
effects and their age. Each resolution is kept in the record (decision, who, note,
time, history) and reported in the run's audit when the run resumes. The command line
is ``petri-decide effects list|show|resolve|summary``.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from ..errors import EffectTransitionError
from ..persistence.coordination import DEFAULT_LEASE_TTL, RunCoordinator
from .records import EffectRecord, EffectState, advance
from .stores import EffectStore

__all__ = ["DECISIONS", "EffectSummary", "ReviewQueue"]

S = EffectState
DECISIONS: Mapping[str, EffectState] = {
    "succeeded": S.SUCCEEDED,
    "failed": S.FAILED_PERMANENT,
    "retry": S.FAILED_RETRYABLE,
    "compensated": S.COMPENSATED,
}
"""Human decisions and the state each one moves an escalated effect to."""
_OPEN = (S.PLANNED, S.IN_FLIGHT, S.UNKNOWN, S.ESCALATED)
_MAX_NOTE = 1000


@dataclass(frozen=True)
class EffectSummary:
    """Counts of records by state, and age (seconds in that state) of the oldest open one."""

    counts: dict[str, int]
    oldest_age: dict[str, float]


class ReviewQueue:
    """Escalated effects of a store, and their resolution by a human.

    Args:
        store: the effect store of the effects.
        clock: wall clock of the resolutions and ages.
        coordinator: run coordinator of the runs (ADR 0003): with it, a resolution
            takes the run's lease (refused while a worker holds the run) and is written
            under it, with its token.
        lease_ttl: lease duration taken for a resolution.
    """

    def __init__(
        self,
        store: EffectStore,
        *,
        clock: Callable[[], float] = time.time,
        coordinator: RunCoordinator | None = None,
        lease_ttl: float = DEFAULT_LEASE_TTL,
    ) -> None:
        self.store = store
        self.clock = clock
        self.coordinator = coordinator
        self.lease_ttl = lease_ttl

    def pending(self) -> list[EffectRecord]:
        """Escalated effects, oldest first."""
        found = [r for r in self.store.records() if r.state is S.ESCALATED]
        return sorted(found, key=lambda r: (r.updated, r.key))

    def get(self, key: str) -> EffectRecord | None:
        """Record of ``key``."""
        return self.store.get(key)

    def summary(self) -> EffectSummary:
        """Counts by state; age of the oldest PLANNED, IN_FLIGHT, UNKNOWN, ESCALATED."""
        now = self.clock()
        counts: dict[str, int] = {}
        oldest: dict[str, float] = {}
        for record in self.store.records():
            name = record.state.value
            counts[name] = counts.get(name, 0) + 1
            if record.state in _OPEN:
                oldest[name] = max(oldest.get(name, 0.0), now - record.updated)
        return EffectSummary(counts, oldest)

    def resolve(
        self,
        key: str,
        decision: str,
        *,
        by: str,
        value: Any = None,
        note: str = "",
    ) -> EffectRecord:
        """Record a human decision on an escalated effect; returns the new record.

        Args:
            key: idempotency key of the effect.
            decision: ``"succeeded"`` (done; ``value`` is its result, JSON), ``"failed"``
                (not done, never send again), ``"retry"`` (not done: the next attempt
                sends again with the same key) or ``"compensated"`` (undone).
            by: who decides (an operator identifier).
            value: result of the effect for ``"succeeded"`` (JSON), replayed as its output.
            note: free text kept in the record (no personal data).
        """
        if decision not in DECISIONS:
            raise ValueError(f"decision must be one of {sorted(DECISIONS)}, not {decision!r}")
        if not isinstance(by, str) or not by.strip():
            raise ValueError("by: who decides is required")
        if len(note) > _MAX_NOTE:
            raise ValueError(f"note: at most {_MAX_NOTE} characters")
        json.dumps(value, allow_nan=False)  # the result must be JSON
        record = self.store.get(key)
        if record is None:
            raise EffectTransitionError(f"no effect {key!r} in the store")
        if record.state is not S.ESCALATED:
            raise EffectTransitionError(f"effect {key!r} is {record.state}, not awaiting review")
        resolution = {"decision": decision, "by": by.strip(), "note": note, "at": self.clock()}
        if self.coordinator is None or not record.run_id:
            new = advance(
                record,
                DECISIONS[decision],
                now=self.clock(),
                by="human",
                value=value,
                resolution=resolution,
            )
            self.store.put(new)
            return new
        lease = self.coordinator.acquire(record.run_id, self.lease_ttl)
        try:
            new = advance(
                record,
                DECISIONS[decision],
                now=self.clock(),
                token=lease.token,
                leased=True,
                by="human",
                value=value,
                resolution=resolution,
            )
            with self.coordinator.fenced(lease):
                self.store.put(new)
            return new
        finally:
            self.coordinator.release(lease)
