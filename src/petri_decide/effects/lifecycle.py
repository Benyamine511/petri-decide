"""Running an external effect through its record (roadmap point 6, ADR 0004).

What is guaranteed, precisely:

- **At most one send attempt per idempotency key under a valid lease**, for each
  attempt the record allows: IN_FLIGHT is written (synced, fenced by the run's lease
  token, compare-and-set on the version) **before** the executor is called, and a
  record found IN_FLIGHT is never sent again: it becomes UNKNOWN.
- **An unknown outcome is never sent again blindly.** UNKNOWN is settled by the
  :class:`Reconciler` of the effect (the remote side is asked about the key), or goes
  to human review (ESCALATED, the run pauses with
  :class:`~petri_decide.errors.EffectReviewRequired`). The only automatic second send
  is after a reconciler answered ``not_executed`` (once per call), or with
  ``on_unknown="retry"``, which is safe only if the remote API deduplicates on the key.
- A completed effect's result is stored and replayed instead of sending again.
- **A missing record of an effect the run already began is never taken for "never
  sent".** Before the IN_FLIGHT record, the key is noted in the run's list of begun
  effects when the store keeps one (:class:`~petri_decide.effects.stores.SupportsBegun`:
  both built-in stores). If the record is missing later (deleted file), the effect is
  recorded UNKNOWN then ESCALATED (human review) and not sent. Limit: if that list is
  lost too (the store folder restored from an older copy, or deleted), the effect reads
  as never sent.

What is **not** guaranteed: exactly-once execution on the remote side. A send that
reached the remote side and whose answer was lost is only known through the
reconciler or a human; a remote API that does not deduplicate on the key can execute
a human-approved retry twice. The key is given to the executor
(:attr:`TaskView.idempotency_key`) so it can pass it on (an ``Idempotency-Key`` header).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

from ..errors import CheckpointError, EffectRejected, EffectReviewRequired, NotExecuted
from ..execution.task import TaskView
from .records import EffectRecord, EffectState, advance
from .stores import EffectStore, SupportsBegun

__all__ = ["Reconciler", "Reconciliation", "run_effect"]

S = EffectState
_HUMAN_DECISIONS = {
    S.SUCCEEDED: "succeeded",
    S.FAILED_PERMANENT: "failed",
    S.FAILED_RETRYABLE: "retry",
    S.COMPENSATED: "compensated",
}


@dataclass(frozen=True)
class Reconciliation:
    """Answer of a :class:`Reconciler` about one key."""

    outcome: Literal["succeeded", "failed", "not_executed", "unknown"]
    value: Any = None
    """Result of the effect when ``succeeded`` (what the executor would have returned)."""

    @classmethod
    def succeeded(cls, value: Any = None) -> Reconciliation:
        """The remote side executed the key; ``value`` is the result to keep."""
        return cls("succeeded", value)

    @classmethod
    def failed(cls) -> Reconciliation:
        """The remote side refused the key for good (nothing happened)."""
        return cls("failed")

    @classmethod
    def not_executed(cls) -> Reconciliation:
        """The remote side never executed the key **and never will** (cancelled, expired)."""
        return cls("not_executed")

    @classmethod
    def unknown(cls) -> Reconciliation:
        """The remote side cannot tell: a human decides."""
        return cls("unknown")


@runtime_checkable
class Reconciler(Protocol):
    """Asks the remote side what became of an effect with an unknown outcome."""

    def reconcile(self, record: EffectRecord) -> Reconciliation:
        """Outcome of ``record.key`` at the remote side. An exception counts as unknown."""
        ...


class _Call:
    """One call of an effect: its record, its transitions, its journal entry."""

    def __init__(
        self,
        task: Any,
        key: str,
        store: EffectStore,
        clock: Callable[[], float],
    ) -> None:
        self.task, self.key, self.store, self.clock = task, key, store, clock
        self.token: int | None = getattr(task, "lease_token", None)
        real = getattr(task, "lease_real", None)
        self.leased: bool | None = real if isinstance(real, bool) else None
        if self.leased is None and self.token is not None:
            self.leased = True  # a token given without its origin: taken as a lease
        self.entry: dict[str, Any] = {"key": key, "path": [], "attempt": 0, "token": None}
        journal = getattr(task, "_effects", None)
        if isinstance(journal, list):
            journal.append(self.entry)

    def move(self, record: EffectRecord | None, state: EffectState, **changes: Any) -> EffectRecord:
        task = self.task
        if record is not None and record.legacy:
            record = dataclasses.replace(
                record,
                run_id=getattr(task, "run_id", ""),
                transition=getattr(task, "transition", ""),
            )
        new = advance(
            record,
            state,
            now=self.clock(),
            key=self.key,
            run_id=getattr(task, "run_id", ""),
            transition=getattr(task, "transition", ""),
            token=self.token,
            leased=self.leased,
            **changes,
        )
        self.fenced(lambda: self.store.put(new))
        self.note(new)
        self.entry["path"].append(state.value)
        return new

    def fenced(self, action: Callable[[], None]) -> None:
        fenced = getattr(self.task, "fenced", None)
        if callable(fenced):
            with fenced():  # refused once the run's lease is lost (ADR 0003)
                action()
        else:
            action()

    @property
    def run_id(self) -> str:
        return str(getattr(self.task, "run_id", ""))

    def remember(self) -> None:
        """Note the key among those the run began, before IN_FLIGHT and the send."""
        store = self.store
        if isinstance(store, SupportsBegun):
            self.fenced(lambda: store.remember_begun(self.run_id, self.key))

    def missing_after_begun(self) -> bool:
        store = self.store
        return isinstance(store, SupportsBegun) and store.was_begun(self.run_id, self.key)

    def note(self, record: EffectRecord) -> None:
        entry = self.entry
        entry["state"] = record.state.value
        entry["attempt"] = record.attempt
        entry["token"] = record.token
        if record.error is not None:
            entry["error_type"] = record.error


def run_effect(
    task: Any,
    key: str,
    *,
    store: EffectStore,
    executor: Callable[[Any], Any],
    reconciler: Reconciler | None,
    on_unknown: str,
    clock: Callable[[], float],
    encode: Callable[[Any], Any],
    decode: Callable[[Any], Any],
) -> Any:
    """Output of the effect of ``task`` under ``key`` (see the module for the guarantee)."""
    call = _Call(task, key, store, clock)
    record = store.get(key)
    if record is not None:
        call.note(record)
        if record.resolution is not None and record.state in _HUMAN_DECISIONS:
            call.entry["resolved_by"] = "human"
            call.entry["decision"] = record.resolution.get("decision")
    sends = 0
    reconciled_retry = False
    while True:
        state = None if record is None else record.state
        if record is None and sends == 0 and call.missing_after_begun():
            # The record of an effect this run began is gone: outcome unknown, reviewed.
            record = call.move(None, S.IN_FLIGHT, by="record_missing")
            record = call.move(record, S.UNKNOWN, by="record_missing")
            record = call.move(record, S.ESCALATED, by="record_missing")
        elif state in (None, S.PLANNED, S.FAILED_RETRYABLE):
            if (sends and not reconciled_retry) or sends >= 2:
                raise NotExecuted(
                    f"effect {key!r} was not executed according to its reconciliation; it "
                    "will be sent again, with the same key, at the next attempt"
                )
            sends += 1
            reconciled_retry = False
            record, done, output = _send(call, record, task, executor, encode)
            if done:
                return output
        elif state is S.IN_FLIGHT:  # a send of an earlier process: it may have happened
            record = call.move(record, S.UNKNOWN, by="resume")
        elif state is S.UNKNOWN and record is not None:
            record = _settle(call, record, reconciler, on_unknown, encode)
            reconciled_retry = record.state is S.FAILED_RETRYABLE
        elif record is not None and record.done:
            return decode(record.value)
        elif state is S.ESCALATED:
            run_id = getattr(task, "run_id", "")
            raise EffectReviewRequired(
                f"run {run_id!r} paused: effect {key!r} has an unknown outcome and awaits a "
                "human decision; nothing was sent again. List it with 'petri-decide effects "
                "list', resolve it with 'petri-decide effects resolve', then resume the run",
                keys=(key,),
            )
        else:  # FAILED_PERMANENT, COMPENSATED
            by = record.history[-1].get("by") if record is not None and record.history else None
            reason = "according to its reconciliation" if by == "reconciler" else "for good"
            raise EffectRejected(f"effect {key!r} failed {reason} ({state}); not sent again")


def _send(
    call: _Call,
    record: EffectRecord | None,
    task: Any,
    executor: Callable[[Any], Any],
    encode: Callable[[Any], Any],
) -> tuple[EffectRecord, bool, Any]:
    call.remember()  # durable and fenced BEFORE the IN_FLIGHT record and the send
    record = call.move(record, S.IN_FLIGHT)  # durable and fenced BEFORE the send
    view = task
    if isinstance(task, TaskView) and task.idempotency_key != call.key:
        view = dataclasses.replace(task, idempotency_key=call.key)
    try:
        output = executor(view)
    except EffectRejected as exc:
        call.move(record, S.FAILED_PERMANENT, error=type(exc).__name__)
        raise
    except NotExecuted as exc:
        call.move(record, S.FAILED_RETRYABLE, error=type(exc).__name__)
        raise
    except Exception as exc:  # noqa: BLE001 (the outcome is unknown: settled, never re-sent blindly)
        return call.move(record, S.UNKNOWN, error=type(exc).__name__), False, None
    try:
        value = encode(output)
    except CheckpointError:  # done, but its result cannot be stored: unknown to replay
        return call.move(record, S.UNKNOWN, error="UnstorableOutput"), False, None
    return call.move(record, S.SUCCEEDED, value=value), True, output


def _settle(
    call: _Call,
    record: EffectRecord,
    reconciler: Reconciler | None,
    on_unknown: str,
    encode: Callable[[Any], Any],
) -> EffectRecord:
    if on_unknown == "retry":
        return call.move(record, S.FAILED_RETRYABLE, by="on_unknown=retry")
    if reconciler is None:
        return call.move(record, S.ESCALATED)
    try:
        answer = reconciler.reconcile(record)
        if not isinstance(answer, Reconciliation):
            raise TypeError("reconcile must return a Reconciliation")
        if answer.outcome == "succeeded":
            value = encode(answer.value)
            return call.move(record, S.RECONCILED, by="reconciler", value=value)
    except Exception as exc:  # noqa: BLE001 (reconciler unavailable: a human decides)
        return call.move(record, S.ESCALATED, by="reconciler", error=type(exc).__name__)
    if answer.outcome == "failed":
        return call.move(record, S.FAILED_PERMANENT, by="reconciler")
    if answer.outcome == "not_executed":
        return call.move(record, S.FAILED_RETRYABLE, by="reconciler")
    return call.move(record, S.ESCALATED, by="reconciler")
