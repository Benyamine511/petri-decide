"""Run coordinator inside the orchestrator: one worker advances a run, a stale one stops.

Roadmap point 5 (ADR 0003). Deterministic: a manual clock drives the leases; the only
background renewal test waits on an event, never on a duration. Synthetic data only.
"""

from __future__ import annotations

import threading

import pytest

from petri_decide import (
    FencedOffError,
    FileCheckpointStore,
    FileReceiptStore,
    FileRunCoordinator,
    Idempotent,
    LeaseLostError,
    MemoryAuditSink,
    MemoryCheckpointStore,
    MemoryRunCoordinator,
    Orchestrator,
    RunLockedError,
)
from petri_decide.audit.chain import verify_audit
from petri_decide.testing import ManualClock

TTL = 30.0
KEY = "synthetic-test-only-coordinator-key-4c2a9e7b1d3f5a6c8e0b2d4f6a8c0e1f"


def _config():
    return {
        "net": {
            "places": ["start", "middle", "done"],
            "initial": {"start": 1},
            "terminal": ["done"],
            "transitions": {
                "first": {"pre": {"start": 1}, "post": {"middle": 1}, "executor": "a"},
                "second": {"pre": {"middle": 1}, "post": {"done": 1}, "executor": "b"},
            },
        }
    }


def _orchestrator(coordinator, store, a, b, **options):
    return Orchestrator(
        _config(),
        executors={"a": a, "b": b},
        checkpoints=store,
        coordinator=coordinator,
        lease_ttl=options.pop("lease_ttl", TTL),
        audit_key=KEY,
        audit_key_env=None,
        **options,
    )


def _pair(tmp_path, clock, kind):
    if kind == "memory":
        return MemoryRunCoordinator(clock=clock, monotonic=clock), MemoryCheckpointStore()
    return (
        FileRunCoordinator(tmp_path / "leases", clock=clock, monotonic=clock),
        FileCheckpointStore(tmp_path / "checkpoints"),
    )


def _crash(task):
    raise SystemExit("synthetic crash")


@pytest.mark.parametrize("kind", ["memory", "file"])
def test_a_run_under_a_coordinator_completes_and_releases_its_lease(tmp_path, kind):
    clock = ManualClock()
    coordinator, store = _pair(tmp_path, clock, kind)
    with _orchestrator(coordinator, store, lambda t: "a-out", lambda t: "b-out") as orch:
        result = orch.run("synthetic request", run_id="run-1")
    assert result.final_state == "done"
    assert store.load("run-1")["generation"] == 5
    coordinator.release(coordinator.acquire("run-1", TTL))  # nothing left held


@pytest.mark.parametrize("kind", ["memory", "file"])
def test_two_workers_racing_on_one_run_exactly_one_advances(tmp_path, kind):
    clock = ManualClock()
    coordinator, store = _pair(tmp_path, clock, kind)
    with (
        _orchestrator(coordinator, store, _crash, _crash) as setup,
        pytest.raises(SystemExit, match="synthetic crash"),
    ):
        setup.run("synthetic request", run_id="run-1")  # leaves a run to resume
    calls: list[str] = []
    refused = threading.Event()
    barrier = threading.Barrier(2)
    outcomes: list[object] = []

    def worker(name):
        def effect(task):
            calls.append(name)
            assert refused.wait(10), "the other worker was never refused"
            return name

        with _orchestrator(coordinator, store, effect, effect) as orch:
            barrier.wait()
            try:
                outcomes.append(orch.resume("run-1"))
            except RunLockedError as exc:
                outcomes.append(exc)
                refused.set()

    threads = [threading.Thread(target=worker, args=(n,)) for n in ("w1", "w2")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(type(o).__name__ for o in outcomes) == ["Result", "RunLockedError"]
    assert len(calls) == 2 and len(set(calls)) == 1  # both steps, by the winner only


def test_a_paused_worker_stops_and_never_overwrites_the_newer_state(tmp_path):
    clock = ManualClock()
    coordinator = FileRunCoordinator(tmp_path / "leases", clock=clock, monotonic=clock)
    store = FileCheckpointStore(tmp_path / "checkpoints")
    sink = MemoryAuditSink()
    effects: list[str] = []
    finished = {}

    def take_over(task):
        effects.append("new:second")
        return "new second"

    def paused_first(task):
        effects.append("old:first")
        clock.advance(TTL + 5)  # the old worker is paused past its lease here
        newer = _orchestrator(coordinator, store, lambda t: "new first", take_over, audit=sink)
        with newer:
            finished["result"] = newer.resume("run-1")
        return "old first"

    def never(task):
        effects.append("old:second")
        return "old second"

    old = _orchestrator(coordinator, store, paused_first, never, audit=sink)
    with old, pytest.raises(LeaseLostError, match="lease"):
        old.run("synthetic request", run_id="run-1")
    assert finished["result"].final_state == "done"
    assert effects == ["old:first", "new:second"]  # the old worker made no further effect
    saved = store.load("run-1")
    assert saved["finished"] and saved["path"] == list(finished["result"].path)
    assert verify_audit(sink.events, key=KEY).ok  # no stray event from the old worker


def test_a_crashed_worker_is_taken_over_after_the_ttl(tmp_path):
    clock = ManualClock()

    class DiesBeforeRelease(FileRunCoordinator):
        def release(self, lease):
            """The process is killed while holding the lease: no release runs."""

    store = FileCheckpointStore(tmp_path / "checkpoints")
    dying = DiesBeforeRelease(tmp_path / "leases", clock=clock, monotonic=clock)
    with (
        _orchestrator(dying, store, _crash, _crash) as crashed,
        pytest.raises(SystemExit, match="synthetic crash"),
    ):
        crashed.run("synthetic request", run_id="run-1")
    survivor = FileRunCoordinator(tmp_path / "leases", clock=clock, monotonic=clock)
    with _orchestrator(survivor, store, lambda t: "a", lambda t: "b") as orch:
        with pytest.raises(RunLockedError, match="already running"):
            orch.resume("run-1")  # the crashed lease is still live before its TTL
        clock.advance(TTL)
        assert orch.resume("run-1").final_state == "done"


def test_a_failed_renewal_stops_before_the_next_effect(tmp_path):
    asked = threading.Event()

    class RenewalFails(MemoryRunCoordinator):
        def renew(self, lease):
            asked.set()
            raise LeaseLostError("synthetic: the lease could not be renewed")

    store = MemoryCheckpointStore()
    effects: list[str] = []

    def long_first(task):
        effects.append("first")
        assert asked.wait(10), "no renewal attempted during the long step"
        return "first"

    def second(task):
        effects.append("second")
        return "second"

    orch = _orchestrator(RenewalFails(), store, long_first, second, lease_ttl=0.6)
    with orch, pytest.raises(LeaseLostError, match="renewed"):
        orch.run("synthetic request", run_id="run-1")
    assert effects == ["first"]
    assert store.load("run-1")["path"] == []  # nothing after the lost renewal was saved


def test_a_receipt_write_of_a_stale_worker_is_refused(tmp_path):
    clock = ManualClock()
    coordinator = MemoryRunCoordinator(clock=clock, monotonic=clock)
    store = MemoryCheckpointStore()
    receipts = FileReceiptStore(tmp_path / "receipts")
    paid: list[str] = []

    def pay(task):
        paid.append(task.idempotency_key)
        return "paid"

    def stale_then_pay(task):
        clock.advance(TTL + 1)
        coordinator.acquire("run-1", TTL)  # another worker owns the run now
        return Idempotent(pay, receipts)(task)

    orch = _orchestrator(coordinator, store, stale_then_pay, lambda t: "b")
    with orch, pytest.raises(LeaseLostError, match="lease"):
        orch.run("synthetic request", run_id="run-1")
    assert paid == []  # the receipt was refused before the payment
    assert list((tmp_path / "receipts").iterdir()) == []


def test_without_a_coordinator_the_run_lock_is_unchanged(tmp_path):
    store = FileCheckpointStore(tmp_path / "checkpoints")
    inside: list[object] = []

    def again(task):
        with Orchestrator(
            _config(), executors={"a": again, "b": lambda t: "b"}, checkpoints=store
        ) as other:
            try:
                other.resume("run-1")
            except RunLockedError as exc:
                inside.append(exc)
        return "a"

    with Orchestrator(
        _config(), executors={"a": again, "b": lambda t: "b"}, checkpoints=store
    ) as orch:
        assert orch.run("synthetic request", run_id="run-1").final_state == "done"
    assert len(inside) == 1 and "already running" in str(inside[0])


def test_the_lease_ttl_must_be_positive():
    with pytest.raises(ValueError, match="lease_ttl"):
        Orchestrator(_config(), executors={"a": str, "b": str}, lease_ttl=0)


def test_a_fenced_off_error_names_the_run_and_tokens_only(tmp_path):
    clock = ManualClock()
    coordinator = MemoryRunCoordinator(clock=clock, monotonic=clock)
    old = coordinator.acquire("run-1", TTL)
    clock.advance(TTL)
    coordinator.acquire("run-1", TTL)
    with pytest.raises(FencedOffError, match="run-1") as caught:
        with coordinator.fenced(old, generation=3):
            pass
    message = str(caught.value)
    assert "run-1" in message and "token 1" in message and "token 2" in message
