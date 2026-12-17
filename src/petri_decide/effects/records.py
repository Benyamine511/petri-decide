"""Effect records and their state machine (roadmap point 6, ADR 0004).

An external effect (a payment, an e-mail, a ticket, an HTTP call that changes something)
has one durable record per idempotency key. Its state only moves along
:data:`TRANSITIONS`::

    (absent) -> PLANNED -> IN_FLIGHT                  written BEFORE the send
    (absent) -> IN_FLIGHT
    IN_FLIGHT -> SUCCEEDED | FAILED_RETRYABLE | FAILED_PERMANENT | UNKNOWN
    FAILED_RETRYABLE -> IN_FLIGHT                     sent again, same key
    UNKNOWN -> RECONCILED | FAILED_RETRYABLE | FAILED_PERMANENT | ESCALATED
    ESCALATED -> SUCCEEDED | FAILED_PERMANENT | FAILED_RETRYABLE | COMPENSATED  (human)
    SUCCEEDED | RECONCILED -> COMPENSATED

:func:`advance` is the only way to build the next record: it refuses an illegal
transition (:class:`~petri_decide.errors.EffectTransitionError`) and a lease token older
than the one already recorded (:class:`~petri_decide.errors.FencedOffError`), and moves
the version by one. Stores write a record only if the stored version is the one before
(compare-and-set): a transition decided on a stale read is refused.

A record never holds the request: only the key, names, states, timestamps, the lease
token, the attempt count, the **type** of the last error (never its message), the result
of a completed effect (needed to replay it, like a checkpoint holds outputs) and, for a
human resolution, who decided what and their note.
"""

from __future__ import annotations

import enum
import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from ..errors import EffectTransitionError, FencedOffError

__all__ = [
    "EFFECT_FORMAT",
    "MAX_HISTORY",
    "TRANSITIONS",
    "EffectRecord",
    "EffectState",
    "advance",
]

EFFECT_FORMAT = "petri-decide/effect@1"
MAX_HISTORY = 32
"""Transitions kept in a record's history (the oldest are dropped beyond it)."""


class EffectState(enum.StrEnum):
    """State of an external effect."""

    PLANNED = "planned"
    """Recorded ahead of its send (nothing sent yet)."""
    IN_FLIGHT = "in_flight"
    """About to be sent, or being sent: durable before the send."""
    SUCCEEDED = "succeeded"
    """Done; its result is stored and replayed instead of sending again."""
    FAILED_RETRYABLE = "failed_retryable"
    """Certainly not done (the executor said so, a reconciler or a human confirmed it);
    the next attempt sends again with the same key."""
    FAILED_PERMANENT = "failed_permanent"
    """Refused for good; never sent again with this key."""
    UNKNOWN = "unknown"
    """Interrupted or ambiguous send: it may have happened. Never sent again blindly."""
    RECONCILED = "reconciled"
    """Done according to the remote side (reconciler); its result is stored."""
    ESCALATED = "escalated"
    """Awaiting a human decision; the run is paused."""
    COMPENSATED = "compensated"
    """Done then undone by a compensating action recorded by a human."""


S = EffectState
TRANSITIONS: Mapping[EffectState | None, frozenset[EffectState]] = {
    None: frozenset({S.PLANNED, S.IN_FLIGHT}),
    S.PLANNED: frozenset({S.IN_FLIGHT}),
    S.IN_FLIGHT: frozenset({S.SUCCEEDED, S.FAILED_RETRYABLE, S.FAILED_PERMANENT, S.UNKNOWN}),
    S.FAILED_RETRYABLE: frozenset({S.IN_FLIGHT}),
    S.UNKNOWN: frozenset({S.RECONCILED, S.FAILED_RETRYABLE, S.FAILED_PERMANENT, S.ESCALATED}),
    S.ESCALATED: frozenset({S.SUCCEEDED, S.FAILED_PERMANENT, S.FAILED_RETRYABLE, S.COMPENSATED}),
    S.SUCCEEDED: frozenset({S.COMPENSATED}),
    S.RECONCILED: frozenset({S.COMPENSATED}),
    S.FAILED_PERMANENT: frozenset(),
    S.COMPENSATED: frozenset(),
}
"""Allowed next states of each state (``None``: no record yet)."""


@dataclass(frozen=True)
class EffectRecord:
    """Durable state of one external effect, identified by its idempotency key."""

    key: str
    state: EffectState
    version: int = 1
    """Number of writes of this record (compare-and-set: a write needs the previous one)."""
    run_id: str = ""
    transition: str = ""
    token: int | None = None
    """Lease token of the last writer (ADR 0003); ``None`` without a run coordinator."""
    attempt: int = 0
    """Number of sends so far (moves at each IN_FLIGHT); the key does not change."""
    value: Any = None
    """Result of a SUCCEEDED or RECONCILED effect, encoded with the checkpoint codec."""
    error: str | None = None
    """Type name of the last error (never its message)."""
    created: float = 0.0
    updated: float = 0.0
    resolution: Mapping[str, Any] | None = None
    """Human decision: ``decision``, ``by``, ``note``, ``at``."""
    history: tuple[Mapping[str, Any], ...] = field(default=(), compare=True)
    """Last :data:`MAX_HISTORY` transitions: ``state``, ``at``, ``token``, ``by``."""
    legacy: bool = field(default=False, compare=False)
    """Read from a receipt written by petri-decide 0.8.1 (``petri-decide/receipt@1``)."""
    leased: bool | None = field(default=None, compare=False)
    """Where ``token`` comes from: ``True`` a run coordinator's lease, ``False`` the 0.8.1
    run lock seen as a coordinator (``StoreClaimCoordinator``, token always 1) or no
    coordinator, ``None`` not recorded (records written before this field existed)."""

    @property
    def done(self) -> bool:
        """The result is stored: replay it instead of sending again."""
        return self.state in (S.SUCCEEDED, S.RECONCILED)

    def to_dict(self) -> dict[str, Any]:
        """JSON form of the record (without the format envelope)."""
        return {
            "key": self.key,
            "state": self.state.value,
            "version": self.version,
            "run_id": self.run_id,
            "transition": self.transition,
            "token": self.token,
            "attempt": self.attempt,
            "value": self.value,
            "error": self.error,
            "created": self.created,
            "updated": self.updated,
            "resolution": None if self.resolution is None else dict(self.resolution),
            "history": [dict(entry) for entry in self.history],
            **({} if self.leased is None else {"leased": self.leased}),
        }


def advance(
    previous: EffectRecord | None,
    state: EffectState,
    *,
    now: float,
    key: str | None = None,
    run_id: str = "",
    transition: str = "",
    token: int | None = None,
    by: str = "run",
    value: Any = None,
    error: str | None = None,
    resolution: Mapping[str, Any] | None = None,
    leased: bool | None = None,
) -> EffectRecord:
    """Next record of an effect, or an error if the move is not allowed.

    Args:
        previous: current record (``None``: none yet, then ``key`` is required).
        state: state to move to.
        now: time of the transition (wall clock, seconds).
        key: idempotency key of a first record.
        run_id: run of a first record.
        transition: transition of a first record.
        token: lease token of the writer; refused if older than the recorded one.
        by: who moved it (``"run"``, ``"reconciler"``, ``"human"``, a policy).
        value: result to store (SUCCEEDED, RECONCILED).
        error: type name of the error that caused the move.
        resolution: human decision (ESCALATED -> ...).
        leased: origin of ``token`` (:attr:`EffectRecord.leased`); ``None`` keeps the
            previous origin.
    """
    current = None if previous is None else previous.state
    name = key if previous is None else previous.key
    if name is None:
        raise ValueError("advance: key is required for a first record")
    if state not in TRANSITIONS[current]:
        raise EffectTransitionError(
            f"effect {name!r}: illegal effect transition {current or 'absent'} -> {state}"
        )
    if not math.isfinite(now):
        raise ValueError("advance: now must be a finite time")
    if (
        previous is not None
        and token is not None
        and previous.token is not None
        and token < previous.token
    ):
        raise FencedOffError(
            f"effect {name!r}: lease token {token} is older than token {previous.token} "
            "of its record (a newer worker took the run over): nothing was written"
        )
    entry = {"state": state.value, "at": now, "token": token, "by": by}
    if previous is None:
        return EffectRecord(
            key=name,
            state=state,
            version=1,
            run_id=run_id,
            transition=transition,
            token=token,
            attempt=1 if state is S.IN_FLIGHT else 0,
            created=now,
            updated=now,
            history=(entry,),
            leased=leased,
        )
    return replace(
        previous,
        state=state,
        version=previous.version + 1,
        token=token if token is not None else previous.token,
        attempt=previous.attempt + (state is S.IN_FLIGHT),
        value=value if state in (S.SUCCEEDED, S.RECONCILED) else previous.value,
        error=error if error is not None else previous.error,
        updated=now,
        resolution=resolution if resolution is not None else previous.resolution,
        history=(*previous.history, entry)[-MAX_HISTORY:],
        legacy=False,
        leased=previous.leased if leased is None else leased,
    )


def record_from_dict(raw: Mapping[str, Any], key: str) -> EffectRecord:
    """Record of a stored JSON object (format envelope already checked); ``ValueError``."""
    if raw.get("key") != key:
        raise ValueError("key mismatch")
    history = raw.get("history") or []
    resolution = raw.get("resolution")
    token = raw.get("token")
    version = raw["version"]
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise ValueError("bad version")
    if token is not None and (not isinstance(token, int) or isinstance(token, bool)):
        raise ValueError("bad token")
    if not isinstance(history, list) or not all(isinstance(h, dict) for h in history):
        raise ValueError("bad history")
    if resolution is not None and not isinstance(resolution, dict):
        raise ValueError("bad resolution")
    leased = raw.get("leased")
    if leased is not None and not isinstance(leased, bool):
        raise ValueError("bad leased")
    return EffectRecord(
        key=key,
        state=EffectState(raw["state"]),
        version=version,
        run_id=str(raw.get("run_id") or ""),
        transition=str(raw.get("transition") or ""),
        token=token,
        attempt=int(raw.get("attempt") or 0),
        value=raw.get("value"),
        error=raw.get("error"),
        created=float(raw.get("created") or 0.0),
        updated=float(raw.get("updated") or 0.0),
        resolution=resolution,
        history=tuple(history),
        leased=leased,
    )


def record_from_receipt(raw: Mapping[str, Any], key: str) -> EffectRecord:
    """Record of a 0.8.1 receipt (``in_flight`` or ``done``); ``ValueError`` otherwise."""
    if raw.get("key") != key:
        raise ValueError("key mismatch")
    status = raw.get("status")
    if status not in ("in_flight", "done"):
        raise ValueError("bad status")
    started = float(raw["started"])
    finished = raw.get("finished")
    state = S.SUCCEEDED if status == "done" else S.IN_FLIGHT
    return EffectRecord(
        key=key,
        state=state,
        version=1,
        attempt=1,
        value=raw.get("value") if status == "done" else None,
        created=started,
        updated=float(finished) if finished is not None else started,
        history=({"state": state.value, "at": started, "token": None, "by": "receipt@1"},),
        legacy=True,
    )
