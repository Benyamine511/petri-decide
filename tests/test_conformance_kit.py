"""The conformance kit catches broken adapters: each defect fails the check made for it.

Deliberately broken synthetic adapters, run through the contracts of petri_decide.testing.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import threading
import unittest

import pytest

from petri_decide import (
    EffectConflictError,
    MemoryCheckpointStore,
    MemoryEffectStore,
    MemoryReceiptStore,
    MemoryRunCoordinator,
    OpenAICompatible,
    Reconciliation,
    RunLockedError,
    Task,
)
from petri_decide.audit.events import AuditEvent
from petri_decide.audit.history import RunHistory
from petri_decide.errors import ExecutionError
from petri_decide.testing import (
    AuditSinkContract,
    CheckpointStoreContract,
    DetectorContract,
    EffectStoreContract,
    HumanPolicyContract,
    LLMExecutorContract,
    ReceiptStoreContract,
    ReconcilerContract,
    RouterContract,
    RunCoordinatorContract,
)
from petri_decide.testing.executors import API_KEY


def _fails(contract, check: str) -> str:
    with pytest.raises(AssertionError, match=r".") as caught:
        getattr(contract, check)()
    return str(caught.value)


# -- checkpoint stores ----------------------------------------------------------------------


class SharedStateStore:
    """Keeps the caller's dictionary itself (no copy)."""

    def __init__(self):
        self.states = {}

    def save(self, run_id, state):
        self.states[run_id] = state

    def load(self, run_id):
        return self.states.get(run_id)

    def delete(self, run_id):
        self.states.pop(run_id, None)

    def list_runs(self):
        return sorted(self.states)


class DeleteThenWriteStore(MemoryCheckpointStore):
    """Deletes the previous state before writing the new one (not atomic)."""

    def save(self, run_id, state):
        self.delete(run_id)
        super().save(run_id, state)


class RawErrorStore(MemoryCheckpointStore):
    """Lets the decoding error of damaged data escape (its message quotes the bytes)."""

    def __init__(self):
        super().__init__()
        self.raw = {}

    def load(self, run_id):
        if run_id in self.raw:
            return json.loads(self.raw[run_id].decode("utf-8"))
        return super().load(run_id)


class LaxClaimsStore(MemoryCheckpointStore):
    """Accepts every claim."""

    def claim(self, run_id):
        pass


def _store_contract(make, **attributes):
    return type("Check", (CheckpointStoreContract,), {"make_store": make, **attributes})()


def test_a_store_sharing_the_caller_dictionary_fails_isolation():
    contract = _store_contract(lambda self, d: SharedStateStore(), durable=False)
    _fails(contract, "test_the_stored_state_is_isolated_from_the_caller")
    with pytest.raises(unittest.SkipTest, match="not durable"):
        contract.test_states_survive_a_new_instance()


def test_a_store_that_deletes_before_writing_fails_the_failed_save_check():
    contract = _store_contract(lambda self, d: DeleteThenWriteStore(), durable=False)
    _fails(contract, "test_a_failed_save_keeps_the_previous_state")


def test_a_store_letting_raw_decoding_errors_escape_fails_error_mapping():
    def write_raw(self, directory, store, run_id, raw, *, freshness=False):
        store.raw[run_id] = raw

    contract = _store_contract(lambda self, d: RawErrorStore(), durable=False, write_raw=write_raw)
    message = _fails(contract, "test_unreadable_data_is_a_checkpoint_error_without_content")
    assert "Error" in message


def test_a_store_accepting_every_claim_fails_exclusivity():
    contract = _store_contract(lambda self, d: LaxClaimsStore(), durable=False)
    _fails(contract, "test_a_claim_is_exclusive_until_released")


def test_optional_capabilities_are_skipped_with_their_reason():
    contract = _store_contract(lambda self, d: SharedStateStore(), durable=False)
    for check, reason in (
        ("test_freshness_records_round_trip_and_go_with_the_run", "SupportsFreshness"),
        ("test_a_claim_is_exclusive_until_released", "SupportsClaims"),
        ("test_purge_deletes_finished_runs_only", "SupportsPurge"),
        ("test_purge_skips_a_claimed_run", "SupportsPurge"),
        ("test_unreadable_data_is_a_checkpoint_error_without_content", "write_raw"),
    ):
        with pytest.raises(unittest.SkipTest, match=reason):
            getattr(contract, check)()


def test_make_store_must_be_implemented():
    with pytest.raises(NotImplementedError, match="make_store"):
        CheckpointStoreContract().test_the_store_follows_the_protocol()


# -- receipt stores --------------------------------------------------------------------------


class ReferenceReceiptStore:
    """Keeps the value object itself and accepts anything (the defects fixed in 0.9)."""

    def __init__(self):
        from petri_decide.execution.idempotency import Receipt

        self.receipt = Receipt
        self.items = {}

    def get(self, key):
        return self.items.get(key)

    def begin(self, key):
        self.items[key] = self.receipt(key, "in_flight", started=1.0)

    def complete(self, key, value):
        self.items[key] = self.receipt(key, "done", value, 1.0, 2.0)

    def release(self, key):
        self.items.pop(key, None)


def test_a_receipt_store_keeping_references_fails_isolation_and_json_checks():
    contract = type(
        "Check",
        (ReceiptStoreContract,),
        {"make_store": lambda self, d: ReferenceReceiptStore(), "durable": False},
    )()
    _fails(contract, "test_the_stored_value_is_isolated_from_the_caller")
    _fails(contract, "test_a_value_that_is_not_json_is_refused_and_keeps_the_receipt")


# -- audit sinks ---------------------------------------------------------------------------------


class ReversingSink:
    def __init__(self):
        self.events = []

    def emit(self, event):
        self.events.insert(0, event)


class WrongHistorySink(ReversingSink):
    def run_history(self, run_id):
        return RunHistory(finished=False, last_seq=1)


def _sink_contract(sink_class):
    return type(
        "Check",
        (AuditSinkContract,),
        {
            "make_sink": lambda self, d: sink_class(),
            "read_back": lambda self, sink, d: [e.to_dict() for e in sink.events],
        },
    )()


def test_a_sink_reordering_events_fails_the_order_check():
    _fails(_sink_contract(ReversingSink), "test_events_are_kept_in_order_with_their_fields")


def test_a_sink_with_a_wrong_history_fails_the_history_check():
    _fails(_sink_contract(WrongHistorySink), "test_the_run_history_matches_the_events")


def test_a_sink_without_read_back_skips_the_checks_that_read_it():
    contract = type("Check", (AuditSinkContract,), {"make_sink": lambda self, d: ReversingSink()})()
    with pytest.raises(unittest.SkipTest, match="read_back"):
        contract.test_events_are_kept_in_order_with_their_fields()
    with pytest.raises(unittest.SkipTest, match="close"):
        contract.test_close_can_be_called_twice()
    assert isinstance(ReversingSink().events, list)
    assert AuditEvent  # imported for the type of the synthetic events


# -- routers and detectors -------------------------------------------------------------------------


class OverconfidentRouter:
    def probabilities(self, text, labels, instruction):
        return {label.name: 0.9 for label in labels}


class ForgetfulRouter:
    def probabilities(self, text, labels, instruction):
        return {labels[0].name: 1.0}


class RandomRouter:
    thread_safe = True

    def __init__(self):
        self.calls = 0
        self.lock = threading.Lock()

    def probabilities(self, text, labels, instruction):
        with self.lock:
            self.calls += 1
            first = 0.2 if self.calls % 2 else 0.4
        return {labels[0].name: first, labels[1].name: 0.5}


def _router_contract(router_class):
    return type("Check", (RouterContract,), {"make_router": lambda self: router_class()})()


def test_routers_breaking_the_probability_contract_fail_it():
    _fails(_router_contract(OverconfidentRouter), "test_probabilities_follow_the_contract")
    _fails(_router_contract(ForgetfulRouter), "test_probabilities_follow_the_contract")
    _fails(_router_contract(RandomRouter), "test_answers_are_deterministic")


def test_a_router_not_declared_thread_safe_skips_the_concurrency_check():
    with pytest.raises(unittest.SkipTest, match="thread_safe"):
        _router_contract(
            OverconfidentRouter
        ).test_concurrent_calls_agree_when_declared_thread_safe()


def test_a_detector_answering_text_fails_the_boolean_check():
    contract = type(
        "Check",
        (DetectorContract,),
        {"make_detector": lambda self: lambda text: "yes" if text else ""},
    )()
    _fails(contract, "test_answers_are_booleans")
    with pytest.raises(unittest.SkipTest, match="positives"):
        contract.test_positives_and_negatives()


def test_a_detector_declared_not_thread_safe_skips_the_concurrency_part():
    class Serial:
        thread_safe = False

        def __call__(self, text):
            return False

    contract = type("Check", (DetectorContract,), {"make_detector": lambda self: Serial()})()
    with pytest.raises(unittest.SkipTest, match="not thread_safe"):
        contract.test_answers_are_deterministic_and_agree_across_threads()


# -- executors and review policies ---------------------------------------------------------------


class RetryingExecutor:
    """Calls the model again after a failure: a hidden retry."""

    sends_to_llm = True

    def __init__(self, inner):
        self.inner = inner
        self.timeout, self.max_tokens, self.model = inner.timeout, inner.max_tokens, inner.model

    def __call__(self, task):
        try:
            return self.inner(task)
        except ExecutionError:  # second call on a fresh budget, invisible to the net
            return self.inner(Task(task.run_id, task.text).view(task.transition, 1)[0])


class LeakyExecutor(RetryingExecutor):
    """Puts the key in its error message."""

    def __call__(self, task):
        try:
            return self.inner(task)
        except ExecutionError as exc:
            raise ExecutionError(f"{exc} (key {API_KEY})") from None


def _executor_contract(wrapper):
    def make(self, base_url, *, model, api_key, timeout, max_tokens, max_response_bytes):
        inner = OpenAICompatible(
            model,
            base_url=base_url,
            api_key=api_key,
            timeout=timeout,
            max_tokens=max_tokens,
            max_response_bytes=max_response_bytes,
        )
        return wrapper(inner)

    return type("Check", (LLMExecutorContract,), {"make_executor": make})()


def test_an_executor_with_a_hidden_retry_fails_the_retry_check():
    _fails(
        _executor_contract(RetryingExecutor),
        "test_server_errors_are_execution_errors_without_hidden_retry",
    )


def test_an_executor_leaking_its_key_fails_the_error_check():
    _fails(_executor_contract(LeakyExecutor), "test_a_malformed_answer_is_an_execution_error")


def test_an_executor_without_size_bound_is_skipped_visibly():
    contract = _executor_contract(lambda inner: inner)
    contract.bounds_response_size = False
    with pytest.raises(unittest.SkipTest, match="size bound"):
        contract.test_an_oversized_answer_is_refused()


def test_a_policy_answering_none_fails_the_boolean_check():
    contract = type("Check", (HumanPolicyContract,), {"make_policy": lambda self: lambda t: None})()
    _fails(contract, "test_answers_are_booleans_even_on_hostile_text")
    with pytest.raises(unittest.SkipTest, match="cases"):
        contract.test_the_stated_cases_are_decided_as_stated()


# -- run coordinators ------------------------------------------------------------------------


class _Wrapped:
    """A correct memory coordinator, with one behavior replaced by each subclass."""

    def __init__(self, clock):
        self.clock = clock
        self.monotonic = clock
        self.inner = MemoryRunCoordinator(clock=clock, monotonic=clock)

    def acquire(self, run_id, ttl):
        return self.inner.acquire(run_id, ttl)

    def renew(self, lease):
        return self.inner.renew(lease)

    def release(self, lease):
        self.inner.release(lease)

    def fenced(self, lease, *, generation=None):
        return self.inner.fenced(lease, generation=generation)


class NeverExpires(_Wrapped):
    """Refuses any takeover while a lease is not released, expired or not."""

    def __init__(self, clock):
        super().__init__(clock)
        self.held = set()

    def acquire(self, run_id, ttl):
        if run_id in self.held:
            raise RunLockedError(f"run {run_id!r} already running")
        lease = super().acquire(run_id, 1e9)
        self.held.add(run_id)
        return lease

    def release(self, lease):
        super().release(lease)
        self.held.discard(lease.run_id)


class ResettingTokens(_Wrapped):
    """Hands out token 1 to every holder."""

    def acquire(self, run_id, ttl):
        return dataclasses.replace(super().acquire(run_id, ttl), token=1)


class NoFencing(_Wrapped):
    """Lets any lease write."""

    def fenced(self, lease, *, generation=None):
        return contextlib.nullcontext()


class AnyoneReleases(_Wrapped):
    """Releases the current lease whoever asks."""

    def __init__(self, clock):
        super().__init__(clock)
        self.current = {}

    def acquire(self, run_id, ttl):
        self.current[run_id] = super().acquire(run_id, ttl)
        return self.current[run_id]

    def release(self, lease):
        super().release(self.current.get(lease.run_id, lease))


class NoGenerationCheck(_Wrapped):
    """Ignores the generation of the write."""

    def fenced(self, lease, *, generation=None):
        return self.inner.fenced(lease)


class RenewsExpired(_Wrapped):
    """Extends any lease, even one that expired or was taken over."""

    def renew(self, lease):
        return dataclasses.replace(lease, expires_at=self.clock() + lease.ttl)


class RacyAcquire(_Wrapped):
    """Checks then takes the lease without a lock (the race is forced by a barrier)."""

    def __init__(self, clock):
        super().__init__(clock)
        self.barrier = threading.Barrier(RunCoordinatorContract.race_threads, timeout=10)
        self.taken = {}

    def acquire(self, run_id, ttl):
        if run_id in self.taken:
            raise RunLockedError(f"run {run_id!r} already running")
        with contextlib.suppress(threading.BrokenBarrierError):
            self.barrier.wait()
        self.taken[run_id] = True
        return dataclasses.replace(
            super().acquire(f"{run_id}-{id(threading.current_thread())}", ttl), run_id=run_id
        )


class RecordsBeforeWriting(_Wrapped):
    """Records the generation before the write, even when the write fails."""

    @contextlib.contextmanager
    def fenced(self, lease, *, generation=None):
        with self.inner.fenced(lease, generation=generation):
            pass
        yield


def _coordinators(broken, durable=False):
    class Contract(RunCoordinatorContract):
        def make_coordinator(self, directory, clock):
            return broken(clock)

    Contract.durable = durable
    return Contract()


@pytest.mark.parametrize(
    ("broken", "check"),
    [
        (NeverExpires, "test_an_expired_lease_is_taken_over_with_a_higher_token"),
        (ResettingTokens, "test_release_then_acquire_increases_the_token"),
        (NoFencing, "test_a_stale_lease_is_fenced_off_without_running_the_write"),
        (AnyoneReleases, "test_releasing_another_lease_is_refused"),
        (NoGenerationCheck, "test_generations_only_move_forward"),
        (RenewsExpired, "test_an_expired_lease_can_neither_renew_nor_write"),
        (RacyAcquire, "test_concurrent_acquires_admit_exactly_one"),
        (RecordsBeforeWriting, "test_a_failed_write_records_no_generation"),
    ],
)
def test_a_broken_coordinator_fails_the_check_made_for_its_defect(broken, check):
    _fails(_coordinators(broken), check)


def test_a_coordinator_declared_durable_must_keep_its_tokens_across_restarts():
    _fails(_coordinators(_Wrapped, durable=True), "test_tokens_survive_a_restart")


def test_a_correct_coordinator_passes_every_check():
    contract = _coordinators(_Wrapped)
    for name in sorted(dir(contract)):
        if name.startswith("test_"):
            try:
                getattr(contract, name)()
            except unittest.SkipTest:
                assert name == "test_tokens_survive_a_restart"


# -- effect stores and reconcilers (roadmap point 6, ADR 0004) -------------------------


class _EffectWrapped(MemoryEffectStore):
    """A correct in-memory effect store, the base of the broken ones below."""


class NoCompareAndSet(MemoryEffectStore):
    """Overwrites whatever is stored (no version check)."""

    def put(self, record):
        with self._lock:
            self._records[record.key] = json.dumps(record.to_dict())


class RacyEffectStore(MemoryEffectStore):
    """Checks the version then writes without a lock (the race is forced by a barrier)."""

    def __init__(self):
        super().__init__()
        self.barrier = threading.Barrier(EffectStoreContract.race_threads, timeout=10)

    def put(self, record):
        found = self.get(record.key)
        if (0 if found is None else found.version) != record.version - 1:
            raise EffectConflictError(f"effect {record.key!r} changed concurrently")
        with contextlib.suppress(threading.BrokenBarrierError):
            self.barrier.wait()
        self._records[record.key] = json.dumps(record.to_dict())


class ReferenceEffectStore:
    """Keeps the caller's record objects (values shared with the caller)."""

    def __init__(self):
        self.records_by_key = {}

    def get(self, key):
        return self.records_by_key.get(key)

    def put(self, record):
        found = self.records_by_key.get(record.key)
        if (0 if found is None else found.version) != record.version - 1:
            raise EffectConflictError(f"effect {record.key!r} changed concurrently")
        self.records_by_key[record.key] = record

    def records(self):
        return iter(list(self.records_by_key.values()))


class ForgetfulEffectStore(MemoryEffectStore):
    """Lists no record."""

    def records(self):
        return iter([])


class DeleteThenWriteEffectStore(MemoryEffectStore):
    """Deletes the record before encoding the new one (a failed write loses it)."""

    def put(self, record):
        found = self.get(record.key)
        if (0 if found is None else found.version) != record.version - 1:
            raise EffectConflictError(f"effect {record.key!r} changed concurrently")
        self._records.pop(record.key, None)
        self._records[record.key] = json.dumps(record.to_dict())


class LeakyEffectStore(MemoryEffectStore):
    """Quotes the stored record in its conflict error."""

    def put(self, record):
        found = self.get(record.key)
        if (0 if found is None else found.version) != record.version - 1:
            raise EffectConflictError(f"conflict with {found!r}")
        super().put(record)


def _effect_stores(make, durable=False):
    return type(
        "Check", (EffectStoreContract,), {"make_store": lambda self, d: make(), "durable": durable}
    )()


@pytest.mark.parametrize(
    ("broken", "check"),
    [
        (NoCompareAndSet, "test_writes_are_compare_and_set_on_the_version"),
        (RacyEffectStore, "test_concurrent_first_writes_admit_exactly_one"),
        (ReferenceEffectStore, "test_the_stored_record_is_isolated_from_the_caller"),
        (ForgetfulEffectStore, "test_records_lists_every_record"),
        (DeleteThenWriteEffectStore, "test_a_failed_write_keeps_the_previous_record"),
        (LeakyEffectStore, "test_errors_hold_no_content"),
    ],
)
def test_a_broken_effect_store_fails_the_check_made_for_its_defect(broken, check):
    _fails(_effect_stores(broken), check)


def test_an_effect_store_declared_durable_must_keep_its_records():
    _fails(_effect_stores(_EffectWrapped, durable=True), "test_records_survive_a_new_instance")


def test_a_correct_effect_store_passes_every_check():
    contract = _effect_stores(_EffectWrapped)
    for name in sorted(dir(contract)):
        if name.startswith("test_"):
            try:
                getattr(contract, name)()
            except unittest.SkipTest:
                assert name == "test_records_survive_a_new_instance"


class LedgerReconciler:
    """A correct reconciler: reads a JSON ledger file of the synthetic remote side."""

    def __init__(self, directory):
        self.path = directory / "ledger.json"

    def _ledger(self):
        return json.loads(self.path.read_text("utf-8")) if self.path.exists() else {}

    def reconcile(self, record):
        entry = self._ledger().get(record.key)
        if entry is None:
            return Reconciliation.not_executed()
        if entry["outcome"] == "succeeded":
            return Reconciliation.succeeded(entry["value"])
        return Reconciliation(entry["outcome"])


def _prepare(self, directory, key, outcome):
    path = directory / "ledger.json"
    ledger = json.loads(path.read_text("utf-8")) if path.exists() else {}
    value = {"paid": 10, "key": key} if outcome == "succeeded" else None
    ledger[key] = {"outcome": outcome, "value": value}
    path.write_text(json.dumps(ledger), "utf-8")
    return value


class InventsSuccess(LedgerReconciler):
    """Reports every key as done, sent or not."""

    def reconcile(self, record):
        return Reconciliation.succeeded({"paid": 10, "key": record.key})


class AnswersADict(LedgerReconciler):
    """Answers a dictionary instead of a Reconciliation."""

    def reconcile(self, record):
        return {"outcome": super().reconcile(record).outcome}


class Flaky(LedgerReconciler):
    """Answers unknown every other time."""

    def __init__(self, directory):
        super().__init__(directory)
        self.calls = 0

    def reconcile(self, record):
        self.calls += 1
        return Reconciliation.unknown() if self.calls % 2 == 0 else super().reconcile(record)


class Confused(LedgerReconciler):
    """Reports a done effect as not executed (a blind resend would follow)."""

    def reconcile(self, record):
        answer = super().reconcile(record)
        return Reconciliation.not_executed() if answer.outcome == "succeeded" else answer


def _reconcilers(make):
    return type(
        "Check",
        (ReconcilerContract,),
        {"make_reconciler": lambda self, d: make(d), "prepare": _prepare},
    )()


@pytest.mark.parametrize(
    ("broken", "check"),
    [
        (InventsSuccess, "test_an_unknown_key_is_never_reported_as_done"),
        (AnswersADict, "test_each_outcome_is_reported"),
        (Flaky, "test_answers_are_stable"),
        (Confused, "test_an_unknown_effect_is_settled_without_a_blind_send"),
    ],
)
def test_a_broken_reconciler_fails_the_check_made_for_its_defect(broken, check):
    _fails(_reconcilers(broken), check)


def test_a_correct_reconciler_passes_every_check():
    contract = _reconcilers(LedgerReconciler)
    for name in sorted(dir(contract)):
        if name.startswith("test_"):
            getattr(contract, name)()


class NonAtomicBegin(MemoryReceiptStore):
    """begin_if_absent checks then records without a lock (forced race)."""

    def __init__(self):
        super().__init__()
        self.barrier = threading.Barrier(8, timeout=10)

    def begin_if_absent(self, key):
        if self.get(key) is not None:
            return False
        with contextlib.suppress(threading.BrokenBarrierError):
            self.barrier.wait()
        self.begin(key)
        return True


def test_a_receipt_store_with_a_racy_begin_if_absent_fails_the_atomicity_check():
    contract = type(
        "Check",
        (ReceiptStoreContract,),
        {"make_store": lambda self, d: NonAtomicBegin(), "durable": False},
    )()
    _fails(contract, "test_begin_if_absent_admits_exactly_one_caller")
