"""Contract of a run coordinator (ADR 0003): leases, fencing tokens, generations."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any

from ..errors import CheckpointError, FencedOffError, LeaseLostError, RunLockedError
from ..persistence.coordination import Lease, RunCoordinator
from ..persistence.store import MemoryCheckpointStore
from ._base import Contract, ManualClock, check, check_equal, example_orchestrator, run_threads

__all__ = ["RunCoordinatorContract"]

TTL = 30.0


def _refused(error: type[BaseException], action: Any) -> BaseException:
    try:
        action()
    except error as exc:
        return exc
    except Exception as exc:
        raise AssertionError(f"{error.__name__} expected, got {type(exc).__name__}: {exc}") from exc
    raise AssertionError(f"{error.__name__} expected, nothing raised")


def _ok(action: Any, what: str) -> Any:
    """Result of ``action``; an error fails the check (the coordinator refused wrongly)."""
    try:
        return action()
    except Exception as exc:
        raise AssertionError(f"{what}: refused with {type(exc).__name__}: {exc}") from exc


def _write(coordinator: RunCoordinator, lease: Lease, generation: int | None = None) -> None:
    with coordinator.fenced(lease, generation=generation):
        pass


class RunCoordinatorContract(Contract):
    """What the orchestrator relies on from a :class:`~petri_decide.persistence.RunCoordinator`.

    Implement :meth:`make_coordinator`; it receives a fresh folder and a
    :class:`ManualClock` that must drive **both** the lease expiry (``clock``) and the
    worker's deadline (``monotonic``), so that every check is deterministic. Set
    ``durable = False`` for a coordinator that does not survive a restart (memory).
    """

    durable = True
    race_threads = 8

    def make_coordinator(self, directory: Path, clock: ManualClock) -> RunCoordinator:
        """A coordinator storing its state in ``directory`` (the same folder reopens it)."""
        raise NotImplementedError

    def _fresh(self, directory: Path, clock: ManualClock | None = None) -> RunCoordinator:
        coordinator = self.make_coordinator(directory, clock or ManualClock(1000.0))
        check(isinstance(coordinator, RunCoordinator), "not a RunCoordinator (protocol)")
        return coordinator

    def test_a_lease_has_a_token_and_an_expiry(self) -> None:
        with self.workspace() as directory:
            clock = ManualClock(1000.0)
            lease = self._fresh(directory, clock).acquire("run-1", TTL)
            check(isinstance(lease, Lease), f"acquire returned {type(lease).__name__}")
            check_equal((lease.run_id, lease.token, lease.ttl), ("run-1", 1, TTL))
            check_equal(lease.expires_at, 1000.0 + TTL)

    def test_a_live_lease_refuses_another_acquire(self) -> None:
        with self.workspace() as directory:
            clock = ManualClock()
            coordinator = self._fresh(directory, clock)
            coordinator.acquire("run-1", TTL)
            clock.advance(TTL - 0.001)
            _refused(RunLockedError, lambda: coordinator.acquire("run-1", TTL))

    def test_an_expired_lease_is_taken_over_with_a_higher_token(self) -> None:
        with self.workspace() as directory:
            clock = ManualClock()
            coordinator = self._fresh(directory, clock)
            old = coordinator.acquire("run-1", TTL)
            clock.advance(TTL)
            new = _ok(lambda: coordinator.acquire("run-1", TTL), "takeover after the TTL")
            check(new.token > old.token, f"token {new.token} after token {old.token}")

    def test_a_stale_lease_is_fenced_off_without_running_the_write(self) -> None:
        with self.workspace() as directory:
            clock = ManualClock()
            coordinator = self._fresh(directory, clock)
            old = coordinator.acquire("run-1", TTL)
            _write(coordinator, old, 1)
            clock.advance(TTL + 1)
            new = coordinator.acquire("run-1", TTL)
            written: list[int] = []

            def late() -> None:
                with coordinator.fenced(old, generation=2):
                    written.append(1)

            _refused(FencedOffError, late)
            check_equal(written, [])
            _ok(lambda: _write(coordinator, new, 2), "write of the new holder")

    def test_an_expired_lease_can_neither_renew_nor_write(self) -> None:
        with self.workspace() as directory:
            clock = ManualClock()
            coordinator = self._fresh(directory, clock)
            lease = coordinator.acquire("run-1", TTL)
            clock.advance(TTL)
            _refused(LeaseLostError, lambda: coordinator.renew(lease))
            _refused(LeaseLostError, lambda: _write(coordinator, lease))
            coordinator.acquire("run-1", TTL)
            _refused(LeaseLostError, lambda: coordinator.renew(lease))

    def test_renewal_extends_the_lease(self) -> None:
        with self.workspace() as directory:
            clock = ManualClock()
            coordinator = self._fresh(directory, clock)
            lease = coordinator.acquire("run-1", TTL)
            clock.advance(TTL / 2)
            renewed = coordinator.renew(lease)
            check_equal((renewed.token, renewed.expires_at), (lease.token, clock() + TTL))
            clock.advance(TTL * 0.9)
            _refused(RunLockedError, lambda: coordinator.acquire("run-1", TTL))
            _ok(lambda: _write(coordinator, renewed), "write under a renewed lease")

    def test_releasing_another_lease_is_refused(self) -> None:
        with self.workspace() as directory:
            clock = ManualClock()
            coordinator = self._fresh(directory, clock)
            old = coordinator.acquire("run-1", TTL)
            clock.advance(TTL)
            new = coordinator.acquire("run-1", TTL)
            _refused(FencedOffError, lambda: coordinator.release(old))
            _refused(RunLockedError, lambda: coordinator.acquire("run-1", TTL))
            _ok(lambda: _write(coordinator, new), "write of the current holder")

    def test_release_then_acquire_increases_the_token(self) -> None:
        with self.workspace() as directory:
            coordinator = self._fresh(directory)
            first = coordinator.acquire("run-1", TTL)
            coordinator.release(first)
            coordinator.release(first)  # twice: harmless
            second = _ok(lambda: coordinator.acquire("run-1", TTL), "acquire after release")
            check(second.token > first.token, f"token {second.token} after {first.token}")
            _refused(FencedOffError, lambda: _write(coordinator, first))

    def test_generations_only_move_forward(self) -> None:
        with self.workspace() as directory:
            coordinator = self._fresh(directory)
            lease = coordinator.acquire("run-1", TTL)
            for generation in (1, 2, 3):
                _write(coordinator, lease, generation)
            for stale in (3, 2):
                _refused(FencedOffError, lambda g=stale: _write(coordinator, lease, g))
            _ok(lambda: _write(coordinator, lease, 4), "a newer generation")
            _ok(lambda: _write(coordinator, lease, 1), "generation 1 (a new run, same id)")

    def test_a_failed_write_records_no_generation(self) -> None:
        with self.workspace() as directory:
            coordinator = self._fresh(directory)
            lease = coordinator.acquire("run-1", TTL)
            _write(coordinator, lease, 1)
            with contextlib.suppress(OSError), coordinator.fenced(lease, generation=2):
                raise OSError("synthetic write failure")
            _ok(lambda: _write(coordinator, lease, 2), "generation 2 again after it failed")

    def test_concurrent_acquires_admit_exactly_one(self) -> None:
        with self.workspace() as directory:
            coordinator = self._fresh(directory)
            won: list[Lease] = []
            errors = run_threads(
                self.race_threads, lambda i: won.append(coordinator.acquire("run-1", TTL))
            )
            check_equal(len(won), 1)
            check(
                len(errors) == self.race_threads - 1
                and all(isinstance(e, RunLockedError) for e in errors),
                f"errors: {[type(e).__name__ for e in errors]}",
            )

    def test_tokens_survive_a_restart(self) -> None:
        if not self.durable:
            self.skip("coordinator declared not durable (durable = False)")
        with self.workspace() as directory:
            clock = ManualClock()
            first = self._fresh(directory, clock)
            first.release(first.acquire("run-1", TTL))
            held = first.acquire("run-1", TTL)
            reopened = self._fresh(directory, clock)
            _refused(RunLockedError, lambda: reopened.acquire("run-1", TTL))
            clock.advance(TTL)
            later = _ok(lambda: reopened.acquire("run-1", TTL), "takeover after a restart")
            check(
                later.token > held.token, f"token {later.token} after a restart, was {held.token}"
            )
            _refused(FencedOffError, lambda: _write(reopened, held))

    def test_runs_are_independent(self) -> None:
        with self.workspace() as directory:
            coordinator = self._fresh(directory)
            first = coordinator.acquire("run-1", TTL)
            second = coordinator.acquire("run-2", TTL)
            _write(coordinator, first, 1)
            _write(coordinator, second, 1)
            coordinator.release(first)
            _refused(RunLockedError, lambda: coordinator.acquire("run-2", TTL))

    def test_invalid_ttl_and_run_id_are_refused(self) -> None:
        with self.workspace() as directory:
            coordinator = self._fresh(directory)
            for ttl in (0, -1.0, float("inf"), float("nan")):
                _refused(ValueError, lambda t=ttl: coordinator.acquire("run-1", t))
            _refused(CheckpointError, lambda: coordinator.acquire("../escape", TTL))

    def test_an_orchestrated_run_releases_its_lease(self) -> None:
        with self.workspace() as directory:
            coordinator = self._fresh(directory)
            with example_orchestrator(
                checkpoints=MemoryCheckpointStore(), coordinator=coordinator
            ) as orch:
                orch.run("synthetic request", run_id="run-1")
            coordinator.release(coordinator.acquire("run-1", TTL))
