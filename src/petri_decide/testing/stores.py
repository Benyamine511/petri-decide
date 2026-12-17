"""Contracts of the checkpoint stores and receipt stores."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, ClassVar

from ..errors import CheckpointError, ReceiptError, RunLockedError, StaleCheckpointError
from ..execution.idempotency import Idempotent, ReceiptStore
from ..execution.task import Task
from ..persistence.store import (
    CheckpointStore,
    SupportsClaims,
    SupportsFreshness,
    SupportsPurge,
)
from ._base import (
    CANARY,
    SYNTHETIC_REQUEST,
    Contract,
    check,
    check_equal,
    example_orchestrator,
    present,
    run_threads,
)

__all__ = ["CheckpointStoreContract", "ReceiptStoreContract"]

AUDIT_KEY = "synthetic-conformance-key-only-for-tests-5b8e1d0c7a2f4e6b9d3c"
"""Synthetic audit key of the end-to-end checks (never a real secret)."""

_UNREADABLE = (
    b'{"text": "' + CANARY.encode() + b" truncated",
    b"\xff\xfe" + CANARY.encode(),
    json.dumps([CANARY]).encode(),
    json.dumps(CANARY).encode(),
    b"42",
)
"""Damaged contents: torn JSON, invalid UTF-8, JSON that is not an object."""


def _state(run_id: str, generation: int = 0, *, finished: bool = False) -> dict[str, Any]:
    return {
        "format": "petri-decide/checkpoint@3",
        "run_id": run_id,
        "generation": generation,
        "finished": finished,
        "text": f"synthetic é ü 中文 {generation}",
        "data": {"nested": [1, 2.5, None, True, {"k": "v"}], "empty": {}},
        "seq": generation,
    }


def _raises(kind: type[BaseException] | tuple[type[BaseException], ...], call: Any) -> Any:
    """The exception ``call()`` raises; AssertionError if it raises nothing."""
    try:
        call()
    except kind as exc:
        return exc
    raise AssertionError(f"{call} did not raise {kind}")


def _recording(store: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Proxy of ``store`` keeping a copy of every checkpoint saved, same capabilities."""
    saved: list[dict[str, Any]] = []

    def save(self: Any, run_id: str, state: dict[str, Any]) -> None:
        store.save(run_id, state)
        saved.append(json.loads(json.dumps(state)))

    def forward(name: str) -> Any:
        return lambda self, *args, **kwargs: getattr(store, name)(*args, **kwargs)

    namespace: dict[str, Any] = {"save": save}
    for name in ("load", "delete", "list_runs", "save_freshness", "load_freshness"):
        if hasattr(store, name):
            namespace[name] = forward(name)
    for name in ("claim", "release", "purge"):
        if hasattr(store, name):
            namespace[name] = forward(name)
    return type("RecordingStore", (), namespace)(), saved


class CheckpointStoreContract(Contract):
    """Contract of a ``CheckpointStore`` and of its optional capabilities.

    Implement :meth:`make_store`; implement :meth:`write_raw` to check unreadable data;
    set ``durable = False`` for a store that does not survive its process (then the
    durability check is skipped, and the production-strict profile refuses the store).
    The optional capabilities (``SupportsFreshness``, ``SupportsClaims``, ``SupportsPurge``)
    are checked when the store implements them, skipped otherwise.
    """

    durable: ClassVar[bool] = True
    """A new store on the same folder sees what an earlier one saved."""

    def make_store(self, directory: Path) -> CheckpointStore:
        """The store to check, keeping its data in ``directory`` if it uses files."""
        raise NotImplementedError("make_store(directory) returns the store to check")

    def write_raw(
        self,
        directory: Path,
        store: CheckpointStore,
        run_id: str,
        raw: bytes,
        *,
        freshness: bool = False,
    ) -> None:
        """Put ``raw`` where the store keeps the checkpoint (or freshness record) of a run."""
        self.skip("write_raw() not implemented: damaged data cannot be simulated")

    # -- protocol and round trip -------------------------------------------------------

    def test_the_store_follows_the_protocol(self) -> None:
        with self.workspace() as directory:
            check(
                isinstance(self.make_store(directory), CheckpointStore),
                "isinstance(self.make_store(directory), CheckpointStore)",
            )

    def test_an_unknown_run_loads_as_none(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            check(store.load("never-saved") is None, 'store.load("never-saved") is None')
            check_equal(store.list_runs(), [])

    def test_a_state_round_trips_exactly(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            store.save("run-1", _state("run-1", 3))
            check_equal(store.load("run-1"), _state("run-1", 3))

    def test_a_save_replaces_the_previous_state(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            store.save("run-1", _state("run-1", 1))
            store.save("run-1", _state("run-1", 2))
            check_equal(store.load("run-1"), _state("run-1", 2))
            check_equal(store.list_runs(), ["run-1"])

    def test_the_stored_state_is_isolated_from_the_caller(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            state = _state("run-1")
            store.save("run-1", state)
            state["data"]["nested"].append("changed after save")
            loaded = present(store.load("run-1"), "the loaded state")
            loaded["data"]["nested"].append("changed after load")
            check_equal(store.load("run-1"), _state("run-1"))

    def test_delete_is_idempotent_and_list_runs_follows(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            store.save("run-a", _state("run-a"))
            store.save("run-b", _state("run-b"))
            check_equal(sorted(store.list_runs()), ["run-a", "run-b"])
            store.delete("run-a")
            store.delete("run-a")
            store.delete("never-saved")
            check(store.load("run-a") is None, 'store.load("run-a") is None')
            check_equal(store.list_runs(), ["run-b"])

    def test_unsafe_run_ids_are_refused(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory / "store")
            for bad in ("../escape", "a/b", "", "x" * 200, "con"):
                _raises(CheckpointError, lambda bad=bad: store.save(bad, _state("x")))
                _raises(CheckpointError, lambda bad=bad: store.load(bad))
            check(
                not (directory / "escape.json").exists(), 'not (directory / "escape.json").exists()'
            )

    # -- failed writes, durability, concurrency ------------------------------------------

    def test_a_failed_save_keeps_the_previous_state(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            store.save("run-1", _state("run-1", 1))
            broken = {**_state("run-1", 2), "not_json": object()}
            _raises(Exception, lambda: store.save("run-1", broken))
            check_equal(store.load("run-1"), _state("run-1", 1))
            check_equal(store.list_runs(), ["run-1"])

    def test_states_survive_a_new_instance(self) -> None:
        if not self.durable:
            self.skip("store declared not durable (durable = False)")
        with self.workspace() as directory:
            self.make_store(directory).save("run-1", _state("run-1", 4))
            check_equal(self.make_store(directory).load("run-1"), _state("run-1", 4))

    def test_concurrent_saves_of_different_runs_are_all_kept(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)

            def work(index: int) -> None:
                for generation in range(10):
                    store.save(f"run-{index}", _state(f"run-{index}", generation))

            check_equal(run_threads(8, work), [])
            for index in range(8):
                check_equal(store.load(f"run-{index}"), _state(f"run-{index}", 9))

    def test_concurrent_saves_of_one_run_never_expose_a_partial_state(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            seen: list[Any] = []

            def work(index: int) -> None:
                if index == 8:  # reader
                    for _ in range(100):
                        seen.append(store.load("shared"))
                    return
                for _ in range(10):
                    store.save("shared", {"writer": index, "payload": [index] * 500})

            check_equal(run_threads(9, work), [])
            final = store.load("shared")
            check(
                final is not None and final["payload"] == [final["writer"]] * 500,
                'final is not None and final["payload"] == [final["writer"]] * 500',
            )
            for state in seen:
                check(
                    state is None or state["payload"] == [state["writer"]] * 500,
                    'state is None or state["payload"] == [state["writer"]] * 500',
                )

    def test_unreadable_data_is_a_checkpoint_error_without_content(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            for raw in _UNREADABLE:
                self.write_raw(directory, store, "damaged", raw)
                error = _raises(Exception, lambda: store.load("damaged"))
                check(isinstance(error, CheckpointError), repr(error))
                check(CANARY not in str(error), str(error))

    # -- freshness records -------------------------------------------------------------

    def _fresh(self, store: CheckpointStore) -> SupportsFreshness:
        if not isinstance(store, SupportsFreshness):
            self.skip("store without SupportsFreshness (optional; production-strict requires it)")
        return store

    def test_freshness_records_round_trip_and_go_with_the_run(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            fresh = self._fresh(store)
            check(fresh.load_freshness("run-1") is None, 'fresh.load_freshness("run-1") is None')
            store.save("run-1", _state("run-1", 1))
            record = {"format": "petri-decide/checkpoint-freshness@1", "generation": 1}
            fresh.save_freshness("run-1", record)
            record["generation"] = 99  # changed after save
            check_equal(fresh.load_freshness("run-1"), {**record, "generation": 1})
            fresh.save_freshness("run-1", {**record, "generation": 2})
            check_equal(fresh.load_freshness("run-1"), {**record, "generation": 2})
            if self.durable:
                again = self._fresh(self.make_store(directory))
                check_equal(again.load_freshness("run-1"), {**record, "generation": 2})
            store.delete("run-1")
            check(fresh.load_freshness("run-1") is None, 'fresh.load_freshness("run-1") is None')

    def test_an_unreadable_freshness_record_is_a_checkpoint_error(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            fresh = self._fresh(store)
            for raw in _UNREADABLE:
                self.write_raw(directory, store, "damaged", raw, freshness=True)
                error = _raises(Exception, lambda: fresh.load_freshness("damaged"))
                check(isinstance(error, CheckpointError), repr(error))
                check(CANARY not in str(error), str(error))

    # -- claims ---------------------------------------------------------------------------

    def _claims(self, store: CheckpointStore) -> SupportsClaims:
        if not isinstance(store, SupportsClaims):
            self.skip("store without SupportsClaims (optional; one process per run_id then)")
        return store

    def test_a_claim_is_exclusive_until_released(self) -> None:
        with self.workspace() as directory:
            store = self._claims(self.make_store(directory))
            store.claim("run-1")
            _raises(RunLockedError, lambda: store.claim("run-1"))
            if self.durable:
                other = self._claims(self.make_store(directory))
                _raises(RunLockedError, lambda: other.claim("run-1"))
            store.release("run-1")
            store.release("run-1")
            store.release("never-claimed")
            store.claim("run-1")
            store.release("run-1")

    def test_concurrent_claims_admit_exactly_one_holder(self) -> None:
        with self.workspace() as directory:
            store = self._claims(self.make_store(directory))
            errors = run_threads(8, lambda index: store.claim("contended"))
            check(
                len(errors) == 7 and all(isinstance(e, RunLockedError) for e in errors),
                "len(errors) == 7 and all(isinstance(e, RunLockedError) for e in errors)",
            )
            store.release("contended")

    # -- retention -----------------------------------------------------------------------

    def test_purge_deletes_finished_runs_only(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            if not isinstance(store, SupportsPurge):
                self.skip("store without SupportsPurge (optional; no retention then)")
            store.save("done", _state("done", 2, finished=True))
            store.save("open", _state("open", 1))
            if isinstance(store, SupportsFreshness):
                store.save_freshness("done", {"generation": 2})
            time.sleep(0.01)
            check_equal(store.purge(0), ["done"])
            check(
                store.load("done") is None and store.load("open") == _state("open", 1),
                'store.load("done") is None and store.load("open") == _state("open", 1)',
            )
            if isinstance(store, SupportsFreshness):
                check(store.load_freshness("done") is None, 'store.load_freshness("done") is None')

    def test_purge_skips_a_claimed_run(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            if not isinstance(store, SupportsPurge) or not isinstance(store, SupportsClaims):
                self.skip("store without both SupportsPurge and SupportsClaims")
            store.save("done", _state("done", 2, finished=True))
            store.claim("done")
            try:
                time.sleep(0.01)
                check_equal(store.purge(0), [])
            finally:
                store.release("done")
            check(store.load("done") is not None, 'store.load("done") is not None')

    # -- with the orchestrator -------------------------------------------------------------

    def test_runs_and_resumes_with_the_orchestrator_without_keeping_content(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            orch = example_orchestrator(checkpoints=store, audit_key=AUDIT_KEY, audit_key_env=None)
            result = orch.run(SYNTHETIC_REQUEST, run_id="conformance-run")
            check_equal(result.final_state, "deployed")
            check_equal(orch.resume("conformance-run").final_state, "deployed")
            state = store.load("conformance-run")
            check(
                state is not None and state["finished"] is True,
                'state is not None and state["finished"] is True',
            )
            check(
                CANARY not in json.dumps(state), "CANARY not in json.dumps(state)"
            )  # finished runs keep no raw content

    def test_an_earlier_checkpoint_is_refused_at_resumption(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            self._fresh(store)
            recording, saved = _recording(store)
            orch = example_orchestrator(
                checkpoints=recording, audit_key=AUDIT_KEY, audit_key_env=None
            )
            orch.run(SYNTHETIC_REQUEST, run_id="conformance-run")
            earlier = next(s for s in saved if not s["finished"] and s["generation"] >= 1)
            store.save("conformance-run", earlier)  # an earlier copy put back
            _raises(StaleCheckpointError, lambda: orch.resume("conformance-run"))


class ReceiptStoreContract(Contract):
    """Contract of a ``ReceiptStore`` (receipts of ``Idempotent`` executors).

    Implement :meth:`make_store`; implement :meth:`write_raw` to check unreadable data;
    ``durable = False`` for a store lost with its process.
    """

    durable: ClassVar[bool] = True
    """A new store on the same folder sees the receipts of an earlier one."""

    def make_store(self, directory: Path) -> ReceiptStore:
        """The store to check, keeping its data in ``directory`` if it uses files."""
        raise NotImplementedError("make_store(directory) returns the store to check")

    def write_raw(self, directory: Path, store: ReceiptStore, key: str, raw: bytes) -> None:
        """Put ``raw`` where the store keeps the receipt of ``key``."""
        self.skip("write_raw() not implemented: damaged data cannot be simulated")

    def test_the_store_follows_the_protocol(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            check(isinstance(store, ReceiptStore), "isinstance(store, ReceiptStore)")
            check(store.get("never-used") is None, 'store.get("never-used") is None')

    def test_a_call_goes_from_in_flight_to_done(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            store.begin("key-1")
            receipt = present(store.get("key-1"), "the receipt")
            check(receipt.in_flight and not receipt.done, "receipt in flight, not done")
            check(
                receipt.value is None and receipt.started > 0,
                "receipt.value is None and receipt.started > 0",
            )
            store.complete("key-1", {"answer": [1, "é"]})
            receipt = present(store.get("key-1"), "the receipt")
            check(receipt.done, "receipt done")
            check_equal(receipt.value, {"answer": [1, "é"]})
            check(
                receipt.finished is not None and receipt.finished >= receipt.started,
                "receipt.finished is not None and receipt.finished >= receipt.started",
            )

    def test_complete_without_begin_and_release(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            store.complete("key-1", "value")
            receipt = store.get("key-1")
            check(
                receipt is not None and receipt.done and receipt.value == "value",
                'receipt is not None and receipt.done and receipt.value == "value"',
            )
            store.release("key-1")
            store.release("key-1")
            store.release("never-used")
            check(store.get("key-1") is None, 'store.get("key-1") is None')

    def test_any_key_is_accepted_and_keys_stay_distinct(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory / "store")
            keys = ["a", "a/b", "../escape", "é 中文", "x" * 500, "run:transition:0"]
            for index, key in enumerate(keys):
                store.begin(key)
                store.complete(key, index)
            for index, key in enumerate(keys):
                receipt = store.get(key)
                check(
                    receipt is not None and receipt.value == index,
                    "receipt is not None and receipt.value == index",
                )
            check(not (directory / "escape").exists(), 'not (directory / "escape").exists()')

    def test_the_stored_value_is_isolated_from_the_caller(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            value: dict[str, Any] = {"items": [1]}
            store.complete("key-1", value)
            value["items"].append("changed after complete")
            receipt = present(store.get("key-1"), "the receipt")
            receipt.value["items"].append("changed after get")
            again = store.get("key-1")
            check(
                again is not None and again.value == {"items": [1]},
                'again is not None and again.value == {"items": [1]}',
            )

    def test_a_value_that_is_not_json_is_refused_and_keeps_the_receipt(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            store.begin("key-1")
            _raises(Exception, lambda: store.complete("key-1", {"not_json": object()}))
            receipt = store.get("key-1")
            check(
                receipt is not None and receipt.in_flight,
                "receipt is not None and receipt.in_flight",
            )

    def test_receipts_survive_a_new_instance(self) -> None:
        if not self.durable:
            self.skip("store declared not durable (durable = False)")
        with self.workspace() as directory:
            self.make_store(directory).complete("key-1", {"v": 1})
            receipt = self.make_store(directory).get("key-1")
            check(
                receipt is not None and receipt.done and receipt.value == {"v": 1},
                'receipt is not None and receipt.done and receipt.value == {"v": 1}',
            )

    def test_concurrent_receipts_are_all_kept(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)

            def work(index: int) -> None:
                for number in range(10):
                    store.begin(f"key-{index}-{number}")
                    store.complete(f"key-{index}-{number}", [index, number])

            check_equal(run_threads(8, work), [])
            for index in range(8):
                for number in range(10):
                    receipt = store.get(f"key-{index}-{number}")
                    check(
                        receipt is not None and receipt.value == [index, number],
                        "receipt is not None and receipt.value == [index, number]",
                    )

    def test_begin_if_absent_admits_exactly_one_caller(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            begin_if_absent = getattr(store, "begin_if_absent", None)
            if not callable(begin_if_absent):
                self.skip("begin_if_absent() not implemented (optional, ADR 0004)")
            won: list[int] = []
            lock = threading.Lock()

            def work(index: int) -> None:
                if begin_if_absent("key-1"):
                    with lock:
                        won.append(index)

            check_equal(run_threads(8, work), [])
            check_equal(len(won), 1)
            check(present(store.get("key-1"), "the receipt").in_flight, "receipt in flight")
            check(not begin_if_absent("key-1"), "a second begin_if_absent is refused")

    def test_an_unreadable_receipt_is_a_receipt_error_without_content(self) -> None:
        with self.workspace() as directory:
            store = self.make_store(directory)
            for raw in _UNREADABLE:
                self.write_raw(directory, store, "damaged", raw)
                error = _raises(Exception, lambda: store.get("damaged"))
                check(isinstance(error, ReceiptError), repr(error))
                check(CANARY not in str(error), str(error))

    def test_an_idempotent_executor_calls_once(self) -> None:
        with self.workspace() as directory:
            calls: list[int] = []

            def pay(task: Any) -> dict[str, int]:
                calls.append(1)
                return {"paid": 10}

            view, _ = Task("conformance-run", "synthetic").view("pay", 1)
            first = Idempotent(pay, self.make_store(directory))
            check(
                first(view) == {"paid": 10} and first(view) == {"paid": 10},
                'first(view) == {"paid": 10} and first(view) == {"paid": 10}',
            )
            if self.durable:
                check_equal(Idempotent(pay, self.make_store(directory))(view), {"paid": 10})
            check_equal(calls, [1])
