"""Run coordinator (roadmap point 5, ADR 0003): leases, fencing tokens, versions.

Memory and file implementations, single machine. Deterministic: a manual clock drives
both the lease records and the local deadlines. Synthetic data only.
"""

from __future__ import annotations

import json
import threading

import pytest

from petri_decide import (
    CheckpointError,
    FencedOffError,
    FileCheckpointStore,
    FileRunCoordinator,
    Lease,
    LeaseLostError,
    MemoryCheckpointStore,
    MemoryRunCoordinator,
    RunCoordinator,
    RunLockedError,
)
from petri_decide.persistence.coordination import LeaseKeeper, StoreClaimCoordinator
from petri_decide.testing import ManualClock

TTL = 30.0


@pytest.fixture(params=["memory", "file"])
def make(request, tmp_path):
    def build(clock):
        if request.param == "memory":
            return MemoryRunCoordinator(clock=clock, monotonic=clock)
        return FileRunCoordinator(tmp_path / "leases", clock=clock, monotonic=clock)

    return build


def test_both_implementations_follow_the_protocol(make):
    assert isinstance(make(ManualClock()), RunCoordinator)


def test_a_lease_carries_a_token_and_an_expiry(make):
    clock = ManualClock(1000.0)
    lease = make(clock).acquire("run-1", TTL)
    assert isinstance(lease, Lease)
    assert (lease.run_id, lease.token, lease.ttl, lease.expires_at) == ("run-1", 1, TTL, 1030.0)


def test_threads_racing_on_the_same_run_exactly_one_acquires(make):
    coordinator = make(ManualClock())
    barrier = threading.Barrier(8)
    won, refused = [], []

    def worker():
        barrier.wait()
        try:
            won.append(coordinator.acquire("run-1", TTL))
        except RunLockedError:
            refused.append(1)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert (len(won), len(refused)) == (1, 7)


def test_a_paused_worker_is_fenced_off_and_the_newer_state_is_kept(make, tmp_path):
    clock = ManualClock()
    coordinator = make(clock)
    store = FileCheckpointStore(tmp_path / "checkpoints")
    old = coordinator.acquire("run-1", TTL)
    with coordinator.fenced(old, generation=1):
        store.save("run-1", {"generation": 1, "writer": "old"})
    clock.advance(TTL + 1)  # the old worker is paused past its lease
    new = coordinator.acquire("run-1", TTL)
    assert new.token > old.token
    with coordinator.fenced(new, generation=2):
        store.save("run-1", {"generation": 2, "writer": "new"})
    written = []
    with pytest.raises(FencedOffError, match="newer lease"):
        with coordinator.fenced(old, generation=2):
            written.append(1)  # never reached
    with pytest.raises(LeaseLostError, match="run-1"):
        coordinator.renew(old)
    assert written == []
    assert store.load("run-1") == {"generation": 2, "writer": "new"}


def test_an_expired_lease_cannot_write_even_before_a_takeover(make):
    clock = ManualClock()
    coordinator = make(clock)
    lease = coordinator.acquire("run-1", TTL)
    clock.advance(TTL)
    with pytest.raises(LeaseLostError, match="expired"):
        with coordinator.fenced(lease):
            pass
    with pytest.raises(LeaseLostError, match="expired"):
        coordinator.renew(lease)


def test_a_crashed_holder_is_taken_over_after_the_ttl_only(make):
    clock = ManualClock()
    coordinator = make(clock)
    crashed = coordinator.acquire("run-1", TTL)  # never released: the holder crashed
    clock.advance(TTL - 1)
    with pytest.raises(RunLockedError, match="already running"):
        coordinator.acquire("run-1", TTL)
    clock.advance(1)
    assert coordinator.acquire("run-1", TTL).token == crashed.token + 1


def test_renewal_extends_the_lease(make):
    clock = ManualClock()
    coordinator = make(clock)
    lease = coordinator.acquire("run-1", TTL)
    clock.advance(20)
    renewed = coordinator.renew(lease)
    assert (renewed.token, renewed.expires_at) == (lease.token, 50.0)
    clock.advance(20)  # past the first expiry, within the renewed one
    with pytest.raises(RunLockedError, match="already running"):
        coordinator.acquire("run-1", TTL)
    with coordinator.fenced(renewed):
        pass


def test_releasing_a_lease_that_is_not_yours_is_refused(make):
    clock = ManualClock()
    coordinator = make(clock)
    old = coordinator.acquire("run-1", TTL)
    clock.advance(TTL)
    new = coordinator.acquire("run-1", TTL)
    with pytest.raises(FencedOffError, match="not the current lease"):
        coordinator.release(old)
    with pytest.raises(RunLockedError, match="already running"):  # the new holder kept its lease
        coordinator.acquire("run-1", TTL)
    coordinator.release(new)
    coordinator.release(new)  # releasing twice is harmless
    assert coordinator.acquire("run-1", TTL).token == new.token + 1


def test_a_forged_lease_is_refused(make):
    coordinator = make(ManualClock())
    lease = coordinator.acquire("run-1", TTL)
    forged = Lease(run_id="run-1", token=lease.token + 5, owner="forged", expires_at=1e12, ttl=TTL)
    with pytest.raises(FencedOffError, match="run-1"):
        coordinator.release(forged)
    same_token = Lease(run_id="run-1", token=lease.token, owner="forged", expires_at=1e12, ttl=TTL)
    with pytest.raises(FencedOffError, match="run-1"):
        with coordinator.fenced(same_token):
            pass


def test_writes_are_conditional_on_the_generation(make):
    coordinator = make(ManualClock())
    lease = coordinator.acquire("run-1", TTL)
    for generation in (1, 2, 3):
        with coordinator.fenced(lease, generation=generation):
            pass
    for stale in (3, 2):
        with pytest.raises(FencedOffError, match="generation"):
            with coordinator.fenced(lease, generation=stale):
                pass
    with coordinator.fenced(lease, generation=5):  # a record lagging behind is accepted
        pass
    with coordinator.fenced(lease, generation=1):  # a new run under the same id
        pass


def test_a_failed_write_does_not_record_its_generation(make):
    coordinator = make(ManualClock())
    lease = coordinator.acquire("run-1", TTL)
    with pytest.raises(OSError, match="disk full"):
        with coordinator.fenced(lease, generation=1):
            raise OSError("disk full (synthetic)")
    with coordinator.fenced(lease, generation=1):
        pass


def test_runs_are_independent(make):
    coordinator = make(ManualClock())
    first = coordinator.acquire("run-1", TTL)
    second = coordinator.acquire("run-2", TTL)
    assert (first.token, second.token) == (1, 1)


def test_invalid_arguments_are_refused(make):
    coordinator = make(ManualClock())
    for ttl in (0, -1.0, float("inf"), float("nan")):
        with pytest.raises(ValueError, match="ttl"):
            coordinator.acquire("run-1", ttl)
    with pytest.raises(CheckpointError, match="invalid run identifier"):
        coordinator.acquire("../escape", TTL)


def test_lease_errors_are_checkpoint_errors():
    assert issubclass(LeaseLostError, CheckpointError)
    assert issubclass(FencedOffError, LeaseLostError)


def test_tokens_stay_monotonic_across_restarts_of_the_file_storage(tmp_path):
    clock = ManualClock()
    first = FileRunCoordinator(tmp_path, clock=clock, monotonic=clock)
    tokens = []
    for _ in range(3):
        lease = first.acquire("run-1", TTL)
        tokens.append(lease.token)
        first.release(lease)
    reopened = FileRunCoordinator(tmp_path, clock=clock, monotonic=clock)
    crashed = reopened.acquire("run-1", TTL)
    tokens.append(crashed.token)
    clock.advance(TTL)
    tokens.append(FileRunCoordinator(tmp_path, clock=clock).acquire("run-1", TTL).token)
    assert tokens == [1, 2, 3, 4, 5]


def test_a_lost_lease_record_does_not_reset_the_token(tmp_path):
    clock = ManualClock()
    coordinator = FileRunCoordinator(tmp_path, clock=clock, monotonic=clock)
    coordinator.release(coordinator.acquire("run-1", TTL))
    (tmp_path / "run-1.lease").write_text("{torn", encoding="utf-8")
    assert coordinator.acquire("run-1", TTL).token == 2


def test_an_unreadable_token_file_is_refused_without_its_content(tmp_path):
    coordinator = FileRunCoordinator(tmp_path)
    (tmp_path / "run-1.fence").write_bytes(b"\xffSECRET-CANARY")
    with pytest.raises(CheckpointError, match="run-1") as caught:
        coordinator.acquire("run-1", TTL)
    assert "CANARY" not in str(caught.value)


# -- the lease keeper used by the orchestrator -------------------------------------------


def test_the_keeper_renews_before_half_of_the_lease_and_stops_after_it():
    clock = ManualClock()
    coordinator = MemoryRunCoordinator(clock=clock, monotonic=clock)
    keeper = LeaseKeeper(coordinator, "run-1", TTL, background=False)
    keeper.check()
    clock.advance(16)  # beyond half of the lease: renewed at the next check
    keeper.check()
    assert keeper.lease.expires_at == 46.0
    clock.advance(TTL)  # paused past the renewed lease: no further effect
    with pytest.raises(LeaseLostError, match="expired"):
        keeper.check()
    keeper.close()


def test_a_failed_renewal_stops_the_keeper_before_the_next_effect():
    clock = ManualClock()
    coordinator = MemoryRunCoordinator(clock=clock, monotonic=clock)
    keeper = LeaseKeeper(coordinator, "run-1", TTL, background=False)
    clock.advance(TTL + 1)
    coordinator.acquire("run-1", TTL)  # another worker took the run over
    with pytest.raises(LeaseLostError, match="lease"):
        keeper.check()
    with pytest.raises(LeaseLostError, match="lease"):  # stays stopped
        keeper.check()
    keeper.close()  # the lease is no longer ours: nothing to release, no error


def test_the_keeper_renews_in_the_background_during_a_long_step():
    renewed = threading.Event()

    class Watched(MemoryRunCoordinator):
        def renew(self, lease):
            fresh = super().renew(lease)
            renewed.set()
            return fresh

    keeper = LeaseKeeper(Watched(), "run-1", 3.0)
    try:
        assert renewed.wait(10), "no background renewal"
        keeper.check()
    finally:
        keeper.close()


# -- edge cases (written after the implementation, for coverage) --------------------------


def test_a_released_lease_can_no_longer_write(make):
    coordinator = make(ManualClock())
    lease = coordinator.acquire("run-1", TTL)
    coordinator.release(lease)
    with pytest.raises(LeaseLostError, match="released"), coordinator.fenced(lease):
        pass


@pytest.mark.parametrize("suffix", ["fence", "lease"])
def test_a_lease_file_of_a_future_format_is_refused(tmp_path, suffix):
    coordinator = FileRunCoordinator(tmp_path)
    future = {"format": "petri-decide/run-lease@9", "token": 7}
    (tmp_path / f"run-1.{suffix}").write_text(json.dumps(future), encoding="utf-8")
    with pytest.raises(CheckpointError, match="unknown lease format"):
        coordinator.acquire("run-1", TTL)


def test_a_run_locked_by_a_write_in_progress_times_out(tmp_path):
    coordinator = FileRunCoordinator(tmp_path, lock_timeout=0.05)
    lease = coordinator.acquire("run-1", TTL)
    inside, done = threading.Event(), threading.Event()

    def writer():
        with coordinator.fenced(lease, generation=1):
            inside.set()
            done.wait(10)

    thread = threading.Thread(target=writer)
    thread.start()
    try:
        assert inside.wait(10)
        with pytest.raises(RunLockedError, match="stayed locked"):
            coordinator.renew(lease)
    finally:
        done.set()
        thread.join()
    assert coordinator.renew(lease).token == lease.token
    with pytest.raises(ValueError, match="lock_timeout"):
        FileRunCoordinator(tmp_path, lock_timeout=0)


def test_a_failed_token_write_leaves_no_temporary_file(tmp_path, monkeypatch):
    coordinator = FileRunCoordinator(tmp_path)

    def broken(fd):
        raise OSError("synthetic fsync failure")

    monkeypatch.setattr("petri_decide.persistence.file_coordinator.os.fsync", broken)
    with pytest.raises(OSError, match="synthetic fsync failure"):
        coordinator.acquire("run-1", TTL)
    monkeypatch.undo()
    assert not list(tmp_path.glob(".tmp-*"))
    assert coordinator.acquire("run-1", TTL).token == 1


def test_the_store_claim_coordinator_keeps_the_0_8_1_lock():
    class FailingClaims(MemoryCheckpointStore):
        def claim(self, run_id):
            raise OSError("synthetic claim failure")

    failing = StoreClaimCoordinator(FailingClaims())
    with pytest.raises(OSError, match="synthetic claim failure"):
        failing.acquire("run-1", TTL)
    store = MemoryCheckpointStore()
    claims = StoreClaimCoordinator(store)
    lease = claims.acquire("run-1", TTL)  # the failed claim above left nothing behind
    assert claims.renew(lease) == lease and lease.expires_at == float("inf")
    other = StoreClaimCoordinator(store)
    with pytest.raises(RunLockedError, match="in this process"):
        other.acquire("run-1", TTL)
    claims.release(lease)
    claims.release(lease)
    with pytest.raises(FencedOffError, match="no longer held"), claims.fenced(lease):
        pass


def test_a_renewal_failing_with_another_error_names_its_type_only():
    clock = ManualClock()

    class Broken(MemoryRunCoordinator):
        def renew(self, lease):
            raise OSError("SECRET-CANARY detail")

    keeper = LeaseKeeper(Broken(clock=clock, monotonic=clock), "run-1", TTL, background=False)
    clock.advance(TTL / 2)
    with pytest.raises(LeaseLostError, match="renewal failed: OSError") as caught:
        keeper.check()
    assert "CANARY" not in str(caught.value)
    keeper.close()
    keeper.close()


def test_the_background_renewal_stops_once_the_lease_is_lost():
    lost = threading.Event()

    class Refuses(MemoryRunCoordinator):
        def renew(self, lease):
            lost.set()
            raise LeaseLostError("synthetic: refused")

    keeper = LeaseKeeper(Refuses(), "run-1", 0.3)
    assert lost.wait(10)
    keeper._thread.join(10)
    assert not keeper._thread.is_alive()
    with pytest.raises(LeaseLostError, match="refused"):
        keeper.check()
    keeper.close()
