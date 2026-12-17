"""Contracts of an effect store and of a reconciler (roadmap point 6, ADR 0004)."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, ClassVar

from ..effects.lifecycle import Reconciler, Reconciliation
from ..effects.records import EffectRecord, EffectState, advance
from ..effects.stores import EffectStore, MemoryEffectStore
from ..errors import EffectConflictError
from ..execution.idempotency import Idempotent
from ..execution.task import Task
from ._base import CANARY, Contract, check, check_equal, present, run_threads

__all__ = ["EffectStoreContract", "ReconcilerContract"]

S = EffectState


def _first(key: str = "run-1:pay:0", **changes: Any) -> EffectRecord:
    return advance(
        None, S.IN_FLIGHT, key=key, run_id="run-1", transition="pay", now=1.0, token=1, **changes
    )


def _refused(error: type[BaseException], action: Any) -> BaseException:
    try:
        action()
    except error as exc:
        return exc
    except Exception as exc:
        raise AssertionError(f"{error.__name__} expected, got {type(exc).__name__}: {exc}") from exc
    raise AssertionError(f"{error.__name__} expected, nothing raised")


def _view(key_run: str = "run-1") -> Any:
    view, _ = Task(key_run, "synthetic request").view("pay", 0)
    return view


class EffectStoreContract(Contract):
    """What the effect lifecycle relies on from an :class:`~petri_decide.effects.EffectStore`.

    Implement :meth:`make_store`; ``durable = False`` for a store lost with its process.
    The state machine is checked before any write (:func:`~petri_decide.effects.advance`);
    the store must make each write atomic, durable and conditional on the version.
    """

    durable: ClassVar[bool] = True
    race_threads: ClassVar[int] = 8

    def make_store(self, directory: Path) -> EffectStore:
        """The store to check, keeping its data in ``directory`` if it uses files."""
        raise NotImplementedError("make_store(directory) returns the store to check")

    def test_the_store_follows_the_protocol(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            check(isinstance(store, EffectStore), "isinstance(store, EffectStore)")
            check(store.get("never-used") is None, 'store.get("never-used") is None')

    def test_a_record_round_trips_exactly(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            record = _first()
            store.put(record)
            check_equal(store.get(record.key), record)
            done = advance(record, S.SUCCEEDED, now=2.0, token=1, value={"a": [1, "é", None]})
            store.put(done)
            check_equal(store.get(record.key), done)
            unknown = advance(_first("run-1:pay:1"), S.UNKNOWN, now=3.0, error="TimeoutError")
            store.put(_first("run-1:pay:1"))
            store.put(unknown)
            escalated = advance(unknown, S.ESCALATED, now=4.0)
            store.put(escalated)
            resolved = advance(
                escalated,
                S.SUCCEEDED,
                now=5.0,
                by="human",
                value=7,
                resolution={"decision": "succeeded", "by": "ops", "note": "n", "at": 5.0},
            )
            store.put(resolved)
            check_equal(store.get(resolved.key), resolved)

    def test_writes_are_compare_and_set_on_the_version(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            record = _first()
            store.put(record)
            _refused(EffectConflictError, lambda: store.put(record))
            skipped = advance(advance(record, S.UNKNOWN, now=2.0), S.ESCALATED, now=3.0)
            _refused(EffectConflictError, lambda: store.put(skipped))
            check_equal(store.get(record.key), record)

    def test_concurrent_first_writes_admit_exactly_one(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            record = _first()
            won: list[int] = []
            lock = threading.Lock()

            def work(index: int) -> None:
                try:
                    store.put(record)
                except EffectConflictError:
                    return
                with lock:
                    won.append(index)

            check_equal(run_threads(self.race_threads, work), [])
            check_equal(len(won), 1)

    def test_concurrent_transitions_from_one_version_admit_exactly_one(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            record = _first()
            store.put(record)
            won: list[int] = []
            lock = threading.Lock()

            def work(index: int) -> None:
                try:
                    store.put(advance(record, S.SUCCEEDED, now=2.0, value=index))
                except EffectConflictError:
                    return
                with lock:
                    won.append(index)

            check_equal(run_threads(self.race_threads, work), [])
            check_equal(len(won), 1)
            check_equal(present(store.get(record.key), "the record").value, won[0])

    def test_records_lists_every_record(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            keys = [f"run-{i}:pay:0" for i in range(5)]
            for key in keys:
                store.put(_first(key))
            check_equal(sorted(r.key for r in store.records()), keys)

    def test_any_key_is_accepted_and_keys_stay_distinct(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory / "store")
            keys = ["a", "a/b", "../escape", "é 中文", "x" * 500, "run:transition:0:invoice-1"]
            for key in keys:
                store.put(_first(key))
            for key in keys:
                check_equal(present(store.get(key), key).key, key)
            check(not (directory / "escape").exists(), 'not (directory / "escape").exists()')

    def test_the_stored_record_is_isolated_from_the_caller(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            value: dict[str, Any] = {"items": [1]}
            store.put(_first())
            store.put(
                advance(
                    present(store.get("run-1:pay:0"), "record"), S.SUCCEEDED, now=2.0, value=value
                )
            )
            value["items"].append("changed after put")
            present(store.get("run-1:pay:0"), "record").value["items"].append("changed after get")
            check_equal(present(store.get("run-1:pay:0"), "record").value, {"items": [1]})

    def test_a_failed_write_keeps_the_previous_record(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            record = _first()
            store.put(record)
            bad = advance(record, S.SUCCEEDED, now=2.0, value={"not_json": object()})
            _refused(Exception, lambda: store.put(bad))
            check_equal(store.get(record.key), record)

    def test_records_survive_a_new_instance(self) -> None:
        if not self.durable:
            self.skip("store declared not durable (durable = False)")
        with self.workspace() as directory:
            record = _first()
            self.make_store(directory).put(record)
            check_equal(self.make_store(directory).get(record.key), record)

    def test_errors_hold_no_content(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            record = _first()
            store.put(record)
            done = advance(record, S.SUCCEEDED, now=2.0, value={"secret": CANARY})
            store.put(done)
            stale = advance(record, S.UNKNOWN, now=3.0)
            error = _refused(EffectConflictError, lambda: store.put(stale))
            check(CANARY not in str(error), str(error))

    def test_an_idempotent_effect_sends_once_and_escalates_an_unknown_outcome(self) -> None:
        with self.workspace() as directory:
            sent: list[str] = []

            def pay(task: Any) -> dict[str, int]:
                sent.append(task.idempotency_key)
                return {"paid": 10}

            store = self.make_store(directory)
            effect = Idempotent(pay, store)
            check_equal(effect(_view()), {"paid": 10})
            check_equal(effect(_view()), {"paid": 10})
            check_equal(sent, ["run-1:pay:0"])
            store.put(_first("run-2:pay:0"))  # a send interrupted by a crash
            error = _refused(Exception, lambda: effect(_view("run-2")))
            check_equal(type(error).__name__, "EffectReviewRequired")
            check_equal(sent, ["run-1:pay:0"])
            check_equal(present(store.get("run-2:pay:0"), "record").state, S.ESCALATED)


class ReconcilerContract(Contract):
    """What the effect lifecycle relies on from a :class:`~petri_decide.effects.Reconciler`.

    Implement :meth:`make_reconciler` and :meth:`prepare`, which makes the remote side
    (a sandbox, a fake of your provider) hold a key in a given outcome.
    """

    def make_reconciler(self, directory: Path) -> Reconciler:
        """The reconciler to check, asking the remote side set up in ``directory``."""
        raise NotImplementedError("make_reconciler(directory) returns the reconciler")

    def prepare(self, directory: Path, key: str, outcome: str) -> Any:
        """Make the remote side hold ``key`` in ``outcome``; return the result if succeeded.

        ``outcome`` is ``"succeeded"``, ``"failed"`` or ``"not_executed"``.
        """
        raise NotImplementedError("prepare(directory, key, outcome) sets the remote side up")

    def _ask(self, reconciler: Reconciler, key: str) -> Reconciliation:
        answer = reconciler.reconcile(_first(key))
        check(isinstance(answer, Reconciliation), f"reconcile returned {type(answer).__name__}")
        return answer

    def test_the_reconciler_follows_the_protocol(self) -> None:
        with self.workspace() as directory:
            reconciler = self.make_reconciler(directory)
            check(isinstance(reconciler, Reconciler), "isinstance(reconciler, Reconciler)")

    def test_each_outcome_is_reported(self) -> None:
        with self.workspace() as directory:
            reconciler = self.make_reconciler(directory)
            for outcome in ("succeeded", "failed", "not_executed"):
                key = f"run-1:pay:{outcome}"
                self.prepare(directory, key, outcome)
                check_equal(self._ask(reconciler, key).outcome, outcome)

    def test_a_success_carries_its_result_as_json(self) -> None:
        with self.workspace() as directory:
            reconciler = self.make_reconciler(directory)
            result = self.prepare(directory, "run-1:pay:0", "succeeded")
            answer = self._ask(reconciler, "run-1:pay:0")
            check_equal(answer.value, result)
            json.dumps(answer.value)

    def test_an_unknown_key_is_never_reported_as_done(self) -> None:
        with self.workspace() as directory:
            answer = self._ask(self.make_reconciler(directory), "run-9:never-sent:0")
            check(answer.outcome in ("not_executed", "unknown"), f"outcome {answer.outcome!r}")

    def test_answers_are_stable(self) -> None:
        with self.workspace() as directory:
            reconciler = self.make_reconciler(directory)
            self.prepare(directory, "run-1:pay:0", "succeeded")
            answers = {self._ask(reconciler, "run-1:pay:0").outcome for _ in range(3)}
            check_equal(answers, {"succeeded"})

    def test_an_unknown_effect_is_settled_without_a_blind_send(self) -> None:
        with self.workspace() as directory:
            reconciler = self.make_reconciler(directory)
            result = self.prepare(directory, "run-1:pay:0", "succeeded")
            sent: list[str] = []

            def pay(task: Any) -> str:
                sent.append(task.idempotency_key)
                return "sent"

            store = MemoryEffectStore()
            store.put(_first("run-1:pay:0"))  # interrupted after the send
            effect = Idempotent(pay, store, reconciler=reconciler)
            check_equal(effect(_view()), result)
            check_equal(sent, [])
            self.prepare(directory, "run-2:pay:0", "not_executed")
            store.put(_first("run-2:pay:0"))  # interrupted before the send
            check_equal(effect(_view("run-2")), "sent")
            check_equal(sent, ["run-2:pay:0"])
