"""External-effect lifecycle (roadmap point 6, ADR 0004): records, stores, reconciliation.

An effect record moves through an explicit state machine (PLANNED, IN_FLIGHT, SUCCEEDED,
FAILED_RETRYABLE, FAILED_PERMANENT, UNKNOWN, RECONCILED, ESCALATED, COMPENSATED).
IN_FLIGHT is durable before the send; an interrupted or ambiguous send becomes UNKNOWN
and is never sent again blindly: a reconciler asks the remote side, otherwise the effect
waits for a human. Clocks are injected; synthetic data only.
"""

from __future__ import annotations

import json
import shutil
import threading
from pathlib import Path

import pytest

from petri_decide import (
    EffectConflictError,
    EffectRecord,
    EffectRejected,
    EffectReviewRequired,
    EffectState,
    EffectStore,
    EffectTransitionError,
    FencedOffError,
    FileEffectStore,
    FileReceiptStore,
    Idempotent,
    LeaseLostError,
    MemoryEffectStore,
    MemoryReceiptStore,
    MemoryRunCoordinator,
    NotExecuted,
    OutcomeUnknown,
    ReceiptError,
    Reconciliation,
    ReviewQueue,
    RunLockedError,
)
from petri_decide.effects import TRANSITIONS, advance
from petri_decide.execution.task import Task
from petri_decide.persistence.coordination import LeaseKeeper
from petri_decide.testing import ManualClock

S = EffectState
CANARY = "CANARY-7f3e-synthetic-person-Zoé-Quartz"
COMPAT = Path(__file__).parent / "fixtures" / "compat_081" / "receipts"


def _view(run_id="run-1", transition="pay", occurrence=0, text="synthetic", **options):
    view, _ = Task(run_id=run_id, text=text).view(transition, 0, occurrence, **options)
    return view


class Remote:
    """A synthetic remote API: what it received, by idempotency key."""

    def __init__(self, fail=None):
        self.sent: list[str] = []
        self.fail = fail
        self.seen_states: list[tuple[str, int | None]] = []

    def executor(self, store=None):
        def send(task):
            if store is not None:
                record = store.get(task.idempotency_key)
                self.seen_states.append((str(record.state), record.token))
            self.sent.append(task.idempotency_key)
            if self.fail is not None:
                raise self.fail
            return {"charged": 10, "key": task.idempotency_key}

        send.sends_to_llm = False
        return send


class Fixed:
    def __init__(self, result):
        self.result = result
        self.asked: list[str] = []

    def reconcile(self, record):
        self.asked.append(record.key)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


@pytest.fixture(params=["memory", "file"])
def store(request, tmp_path):
    if request.param == "memory":
        return MemoryEffectStore()
    return FileEffectStore(tmp_path / "effects")


# -- state machine -----------------------------------------------------------------------


def test_the_state_machine_is_explicit():
    assert TRANSITIONS[None] == {S.PLANNED, S.IN_FLIGHT}
    assert TRANSITIONS[S.PLANNED] == {S.IN_FLIGHT}
    assert TRANSITIONS[S.IN_FLIGHT] == {
        S.SUCCEEDED,
        S.FAILED_RETRYABLE,
        S.FAILED_PERMANENT,
        S.UNKNOWN,
    }
    assert TRANSITIONS[S.UNKNOWN] == {
        S.RECONCILED,
        S.FAILED_RETRYABLE,
        S.FAILED_PERMANENT,
        S.ESCALATED,
    }
    assert TRANSITIONS[S.FAILED_RETRYABLE] == {S.IN_FLIGHT}
    assert TRANSITIONS[S.ESCALATED] == {
        S.SUCCEEDED,
        S.FAILED_PERMANENT,
        S.FAILED_RETRYABLE,
        S.COMPENSATED,
    }
    assert TRANSITIONS[S.SUCCEEDED] == TRANSITIONS[S.RECONCILED] == {S.COMPENSATED}
    assert TRANSITIONS[S.FAILED_PERMANENT] == TRANSITIONS[S.COMPENSATED] == frozenset()


@pytest.mark.parametrize(
    ("start", "target"),
    [
        (None, S.SUCCEEDED),
        (None, S.UNKNOWN),
        (S.IN_FLIGHT, S.IN_FLIGHT),
        (S.IN_FLIGHT, S.RECONCILED),
        (S.SUCCEEDED, S.IN_FLIGHT),
        (S.UNKNOWN, S.IN_FLIGHT),
        (S.ESCALATED, S.IN_FLIGHT),
        (S.FAILED_PERMANENT, S.IN_FLIGHT),
        (S.COMPENSATED, S.SUCCEEDED),
    ],
)
def test_illegal_transitions_are_refused(start, target):
    previous = None
    if start is not None:
        previous = EffectRecord(key="k", state=start, version=3)
    with pytest.raises(EffectTransitionError, match="illegal effect transition"):
        advance(previous, target, key="k", now=1.0)


def test_a_transition_moves_the_version_and_keeps_a_history():
    first = advance(None, S.IN_FLIGHT, key="k", run_id="r", transition="t", now=5.0, token=2)
    assert (first.version, first.attempt, first.token, first.created) == (1, 1, 2, 5.0)
    second = advance(first, S.SUCCEEDED, now=6.0, token=2, value={"ok": 1})
    assert (second.version, second.value, second.updated, second.created) == (
        2,
        {"ok": 1},
        6.0,
        5.0,
    )
    assert [(h["state"], h["at"], h["token"]) for h in second.history] == [
        ("in_flight", 5.0, 2),
        ("succeeded", 6.0, 2),
    ]


def test_a_transition_with_an_older_lease_token_is_fenced_off():
    record = advance(None, S.IN_FLIGHT, key="k", now=1.0, token=5)
    with pytest.raises(FencedOffError, match="token 4 is older than token 5"):
        advance(record, S.SUCCEEDED, now=2.0, token=4)


def test_the_history_is_bounded():
    record = advance(None, S.IN_FLIGHT, key="k", now=0.0)
    for step in range(100):
        record = advance(record, S.FAILED_RETRYABLE, now=float(step), error="NotExecuted")
        record = advance(record, S.IN_FLIGHT, now=float(step))
    assert record.attempt == 101
    assert len(record.history) == 32


# -- stores ------------------------------------------------------------------------------


def test_a_record_round_trips(store):
    assert isinstance(store, EffectStore)
    assert store.get("run-1:pay:0") is None
    record = advance(
        None, S.IN_FLIGHT, key="run-1:pay:0", run_id="run-1", transition="pay", now=1.0, token=1
    )
    store.put(record)
    assert store.get("run-1:pay:0") == record
    done = advance(record, S.SUCCEEDED, now=2.0, token=1, value={"a": [1, "é"]})
    store.put(done)
    assert store.get("run-1:pay:0") == done
    assert [r.key for r in store.records()] == ["run-1:pay:0"]


def test_writes_are_compare_and_set_on_the_version(store):
    record = advance(None, S.IN_FLIGHT, key="k", now=1.0)
    store.put(record)
    with pytest.raises(EffectConflictError, match="changed concurrently"):
        store.put(record)  # a second "first write"
    with pytest.raises(EffectConflictError, match="changed concurrently"):
        store.put(advance(advance(record, S.UNKNOWN, now=2.0), S.ESCALATED, now=3.0))
    assert store.get("k") == record


def test_concurrent_first_writes_admit_exactly_one(store):
    record = advance(None, S.IN_FLIGHT, key="k", now=1.0)
    outcomes: list[str] = []

    def work():
        try:
            store.put(record)
            outcomes.append("written")
        except EffectConflictError:
            outcomes.append("conflict")

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["conflict"] * 7 + ["written"]


def test_file_records_survive_a_new_instance_and_are_private(tmp_path):
    store = FileEffectStore(tmp_path / "effects")
    record = advance(None, S.IN_FLIGHT, key="k", now=1.0, token=3)
    store.put(record)
    assert FileEffectStore(tmp_path / "effects").get("k") == record
    raw = json.loads(next((tmp_path / "effects").glob("*.json")).read_text("utf-8"))
    assert raw["format"] == "petri-decide/effect@1"
    assert raw["format_version"] == 1
    assert raw["state"] == "in_flight"
    assert raw["token"] == 3


def test_a_future_or_damaged_record_is_a_receipt_error_without_content(tmp_path):
    store = FileEffectStore(tmp_path / "effects")
    store.put(advance(None, S.IN_FLIGHT, key="k", now=1.0))
    path = next((tmp_path / "effects").glob("*.json"))
    raw = json.loads(path.read_text("utf-8"))
    path.write_text(json.dumps({**raw, "format": "petri-decide/effect@9", "format_version": 9}))
    with pytest.raises(ReceiptError, match="newer"):
        store.get("k")
    path.write_bytes(b"\xff" + CANARY.encode())
    with pytest.raises(ReceiptError, match="unreadable") as caught:
        store.get("k")
    assert CANARY not in str(caught.value)


def test_receipts_written_by_0_8_1_are_still_read(tmp_path):
    shutil.copytree(COMPAT, tmp_path / "receipts")
    store = FileEffectStore(tmp_path / "receipts")
    record = store.get("compat-finished:run_llm:0")
    assert (record.state, record.value, record.legacy, record.version) == (
        S.SUCCEEDED,
        "ok",
        True,
        1,
    )
    calls = []
    effect = Idempotent(lambda task: calls.append(1), store)
    view = _view("compat-finished", "run_llm")
    assert effect(view) == "ok"
    assert calls == []


def test_a_legacy_in_flight_receipt_is_read_as_in_flight_then_unknown(tmp_path):
    legacy = FileReceiptStore(tmp_path / "receipts")
    legacy.begin("run-1:pay:0")
    store = FileEffectStore(tmp_path / "receipts")
    assert store.get("run-1:pay:0").state is S.IN_FLIGHT
    remote = Remote()
    with pytest.raises(EffectReviewRequired, match="awaits a human decision"):
        Idempotent(remote.executor(), store)(_view())
    assert remote.sent == []
    assert store.get("run-1:pay:0").state is S.ESCALATED


# -- lifecycle through Idempotent ------------------------------------------------------


def test_in_flight_is_durable_before_the_send_then_the_result_is_kept(store):
    remote = Remote()
    effect = Idempotent(remote.executor(store), store, clock=ManualClock(100.0))
    assert effect(_view()) == {"charged": 10, "key": "run-1:pay:0"}
    assert remote.seen_states == [("in_flight", None)]
    record = store.get("run-1:pay:0")
    assert (record.state, record.attempt, record.run_id, record.transition) == (
        S.SUCCEEDED,
        1,
        "run-1",
        "pay",
    )
    assert effect(_view()) == {"charged": 10, "key": "run-1:pay:0"}
    assert remote.sent == ["run-1:pay:0"]  # replayed from the record, not sent again


def test_the_key_is_deterministic_and_given_to_the_remote_api(store):
    remote = Remote()
    effect = Idempotent(remote.executor(), store, key=lambda task: "invoice-42")
    effect(_view(occurrence=3))
    assert remote.sent == ["run-1:pay:3:invoice-42"]
    assert store.get("run-1:pay:3:invoice-42").state is S.SUCCEEDED


def test_not_executed_is_retryable_with_the_same_key(store):
    remote = Remote(fail=NotExecuted("synthetic validation refused before any debit"))
    effect = Idempotent(remote.executor(), store)
    with pytest.raises(NotExecuted, match="synthetic validation refused"):
        effect(_view())
    assert store.get("run-1:pay:0").state is S.FAILED_RETRYABLE
    remote.fail = None
    effect(_view())
    record = store.get("run-1:pay:0")
    assert (record.state, record.attempt) == (S.SUCCEEDED, 2)
    assert remote.sent == ["run-1:pay:0", "run-1:pay:0"]


def test_a_permanent_rejection_is_never_sent_again(store):
    remote = Remote(fail=EffectRejected("synthetic card declined"))
    effect = Idempotent(remote.executor(), store)
    with pytest.raises(EffectRejected, match="synthetic card declined"):
        effect(_view())
    with pytest.raises(EffectRejected, match="failed for good"):
        effect(_view())
    assert remote.sent == ["run-1:pay:0"]
    assert store.get("run-1:pay:0").state is S.FAILED_PERMANENT


def test_an_ambiguous_failure_becomes_unknown_then_waits_for_a_human(store):
    remote = Remote(fail=TimeoutError("synthetic timeout"))
    effect = Idempotent(remote.executor(), store)
    with pytest.raises(EffectReviewRequired, match="run-1:pay:0"):
        effect(_view())
    record = store.get("run-1:pay:0")
    assert record.state is S.ESCALATED
    assert record.error == "TimeoutError"
    assert [h["state"] for h in record.history] == ["in_flight", "unknown", "escalated"]
    remote.fail = None
    with pytest.raises(EffectReviewRequired, match="awaits a human decision"):
        effect(_view())
    assert remote.sent == ["run-1:pay:0"]  # never sent again blindly


def test_a_crash_after_in_flight_is_unknown_and_never_resent(store):
    store.put(advance(None, S.IN_FLIGHT, key="run-1:pay:0", now=1.0, token=None))
    remote = Remote()
    with pytest.raises(EffectReviewRequired, match="awaits a human decision"):
        Idempotent(remote.executor(), store)(_view())
    assert remote.sent == []
    assert [h["state"] for h in store.get("run-1:pay:0").history] == [
        "in_flight",
        "unknown",
        "escalated",
    ]


def test_a_reconciler_confirms_a_remote_success(store):
    store.put(advance(None, S.IN_FLIGHT, key="run-1:pay:0", now=1.0))
    remote, reconciler = Remote(), Fixed(Reconciliation.succeeded({"charged": 10}))
    output = Idempotent(remote.executor(), store, reconciler=reconciler)(_view())
    assert output == {"charged": 10}
    assert remote.sent == []
    assert reconciler.asked == ["run-1:pay:0"]
    record = store.get("run-1:pay:0")
    assert (record.state, record.value) == (S.RECONCILED, {"charged": 10})


def test_a_reconciler_reports_a_remote_failure(store):
    store.put(advance(None, S.IN_FLIGHT, key="run-1:pay:0", now=1.0))
    remote = Remote()
    effect = Idempotent(remote.executor(), store, reconciler=Fixed(Reconciliation.failed()))
    with pytest.raises(EffectRejected, match="reconciliation"):
        effect(_view())
    assert remote.sent == []
    assert store.get("run-1:pay:0").state is S.FAILED_PERMANENT


def test_a_reconciler_that_finds_nothing_lets_the_effect_be_sent_once(store):
    store.put(advance(None, S.IN_FLIGHT, key="run-1:pay:0", now=1.0))
    remote = Remote()
    effect = Idempotent(remote.executor(), store, reconciler=Fixed(Reconciliation.not_executed()))
    effect(_view())
    assert remote.sent == ["run-1:pay:0"]
    states = [h["state"] for h in store.get("run-1:pay:0").history]
    assert states == ["in_flight", "unknown", "failed_retryable", "in_flight", "succeeded"]


def test_not_executed_twice_in_one_call_is_not_resent_in_a_loop(store):
    remote = Remote(fail=TimeoutError("synthetic timeout"))
    effect = Idempotent(remote.executor(), store, reconciler=Fixed(Reconciliation.not_executed()))
    with pytest.raises(NotExecuted, match="next attempt"):
        effect(_view())
    assert remote.sent == ["run-1:pay:0", "run-1:pay:0"]
    assert store.get("run-1:pay:0").state is S.FAILED_RETRYABLE


@pytest.mark.parametrize(
    "answer", [Reconciliation.unknown(), ConnectionError("synthetic provider down")]
)
def test_an_unavailable_or_unsure_reconciler_escalates(store, answer):
    store.put(advance(None, S.IN_FLIGHT, key="run-1:pay:0", now=1.0))
    remote = Remote()
    with pytest.raises(EffectReviewRequired, match="awaits a human decision"):
        Idempotent(remote.executor(), store, reconciler=Fixed(answer))(_view())
    record = store.get("run-1:pay:0")
    assert record.state is S.ESCALATED
    assert remote.sent == []
    if isinstance(answer, BaseException):
        assert record.error == "ConnectionError"


def test_on_unknown_retry_sends_again_with_the_same_key(store):
    store.put(advance(None, S.IN_FLIGHT, key="run-1:pay:0", now=1.0))
    remote = Remote()
    Idempotent(remote.executor(), store, on_unknown="retry")(_view())
    assert remote.sent == ["run-1:pay:0"]
    record = store.get("run-1:pay:0")
    assert record.state is S.SUCCEEDED
    assert record.history[2]["by"] == "on_unknown=retry"


def test_a_stale_lease_token_is_refused_before_anything_is_sent():
    clock = ManualClock(1000.0)
    coordinator = MemoryRunCoordinator(clock=clock, monotonic=clock)
    old = LeaseKeeper(coordinator, "run-1", 30.0, background=False)
    clock.advance(31.0)
    newer = coordinator.acquire("run-1", 30.0)
    store, remote = MemoryEffectStore(), Remote()
    view = _view(fence=old.fenced, token=old.lease.token)
    with pytest.raises(LeaseLostError, match="lease"):
        Idempotent(remote.executor(), store)(view)
    assert remote.sent == []
    assert store.get("run-1:pay:0") is None
    # A record written under the newer lease refuses the older token too.
    store.put(advance(None, S.IN_FLIGHT, key="run-1:pay:0", now=1.0, token=newer.token))
    with pytest.raises(FencedOffError, match="older than token"):
        Idempotent(remote.executor(), store)(_view(token=old.lease.token))
    assert remote.sent == []


def test_records_and_errors_hold_no_request_content(tmp_path):
    store = FileEffectStore(tmp_path / "effects")
    remote = Remote(fail=RuntimeError(f"synthetic provider echoed {CANARY}"))
    with pytest.raises(EffectReviewRequired, match="awaits a human decision") as caught:
        Idempotent(remote.executor(), store)(_view(text=f"pay for {CANARY}"))
    assert CANARY not in str(caught.value)
    for path in (tmp_path / "effects").iterdir():
        assert CANARY not in path.read_text("utf-8")
    assert store.get("run-1:pay:0").error == "RuntimeError"


# -- human review queue ----------------------------------------------------------------


def _escalated(store, key="run-1:pay:0", at=10.0):
    record = advance(None, S.IN_FLIGHT, key=key, run_id=key.split(":")[0], transition="pay", now=at)
    store.put(record)
    for state in (S.UNKNOWN, S.ESCALATED):
        record = advance(record, state, now=at)
        store.put(record)
    return record


def test_the_review_queue_lists_and_resolves_escalated_effects(store):
    clock = ManualClock(100.0)
    queue = ReviewQueue(store, clock=clock)
    _escalated(store, "run-1:pay:0")
    _escalated(store, "run-2:pay:0", at=40.0)
    store.put(advance(None, S.IN_FLIGHT, key="run-3:pay:0", now=50.0))
    assert [r.key for r in queue.pending()] == ["run-1:pay:0", "run-2:pay:0"]
    summary = queue.summary()
    assert summary.counts == {"escalated": 2, "in_flight": 1}
    assert summary.oldest_age == {"escalated": 90.0, "in_flight": 50.0}
    done = queue.resolve(
        "run-1:pay:0",
        "succeeded",
        value={"charged": 10},
        by="ops-1",
        note="seen in the provider console",
    )
    assert (done.state, done.value) == (S.SUCCEEDED, {"charged": 10})
    assert done.resolution == {
        "decision": "succeeded",
        "by": "ops-1",
        "note": "seen in the provider console",
        "at": 100.0,
    }
    assert queue.resolve("run-2:pay:0", "retry", by="ops-1").state is S.FAILED_RETRYABLE
    assert [r.key for r in queue.pending()] == []


@pytest.mark.parametrize(
    ("decision", "state"), [("failed", S.FAILED_PERMANENT), ("compensated", S.COMPENSATED)]
)
def test_other_resolutions(store, decision, state):
    _escalated(store)
    assert ReviewQueue(store).resolve("run-1:pay:0", decision, by="ops-1").state is state


def test_only_an_escalated_effect_can_be_resolved(store):
    queue = ReviewQueue(store)
    with pytest.raises(EffectTransitionError, match="no effect"):
        queue.resolve("run-9:pay:0", "succeeded", by="ops-1")
    store.put(advance(None, S.IN_FLIGHT, key="run-1:pay:0", now=1.0))
    with pytest.raises(EffectTransitionError, match="not awaiting review"):
        queue.resolve("run-1:pay:0", "succeeded", by="ops-1")
    _escalated(store, "run-2:pay:0")
    with pytest.raises(ValueError, match="decision"):
        queue.resolve("run-2:pay:0", "maybe", by="ops-1")
    with pytest.raises(ValueError, match="by"):
        queue.resolve("run-2:pay:0", "failed", by="")


def test_a_resolution_waits_for_the_run_lease(store):
    clock = ManualClock(1000.0)
    coordinator = MemoryRunCoordinator(clock=clock, monotonic=clock)
    _escalated(store)
    held = coordinator.acquire("run-1", 30.0)
    queue = ReviewQueue(store, coordinator=coordinator, clock=clock)
    with pytest.raises(RunLockedError, match="running"):
        queue.resolve("run-1:pay:0", "failed", by="ops-1")
    assert store.get("run-1:pay:0").state is S.ESCALATED
    coordinator.release(held)
    done = queue.resolve("run-1:pay:0", "failed", by="ops-1")
    assert done.token == held.token + 1  # written under the resolver's own lease


# -- receipt stores: atomic begin (L3) -------------------------------------------------


@pytest.mark.parametrize("kind", ["memory", "file"])
def test_receipt_begin_if_absent_is_atomic(tmp_path, kind):
    receipts = MemoryReceiptStore() if kind == "memory" else FileReceiptStore(tmp_path / "r")
    won: list[bool] = []
    threads = [
        threading.Thread(target=lambda: won.append(receipts.begin_if_absent("k"))) for _ in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(won) == [False] * 7 + [True]
    assert receipts.get("k").in_flight


def test_two_callers_that_both_read_no_receipt_still_send_once(tmp_path):
    class BothRead(FileReceiptStore):
        """Both callers read "no receipt" before either records its call (the race)."""

        barrier = threading.Barrier(2)

        def get(self, key):
            found = super().get(key)
            self.barrier.wait(30)
            return found

    sent: list[int] = []

    def pay(task):
        sent.append(1)
        return "ok"

    pay.sends_to_llm = False
    effect = Idempotent(pay, BothRead(tmp_path / "r"))
    outcomes: list[str] = []

    def call():
        try:
            outcomes.append(effect(_view()))
        except OutcomeUnknown:
            outcomes.append("unknown")

    threads = [threading.Thread(target=call) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sent == [1]
    # The loser returns the stored output if the winner already finished, else it
    # raises OutcomeUnknown: never a second call.
    assert sorted(outcomes) in (["ok", "ok"], ["ok", "unknown"])
