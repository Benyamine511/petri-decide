"""Run coordinator: leases, fencing tokens and versioned writes (ADR 0003, one machine).

A worker **acquires** a lease on a ``run_id`` for a time to live (TTL), **renews** it
while it works and **releases** it at the end. Each lease carries a **fencing token**,
a strictly increasing integer per run: a worker whose lease expired (paused, hung or
crashed) and was taken over holds an older token, and every durable write made under
:meth:`RunCoordinator.fenced` (checkpoint, freshness record, idempotency receipt) is
refused for it (:class:`~petri_decide.errors.FencedOffError`) before anything is
written. A checkpoint write also states its **generation**: one that is not newer than
the last generation written for the run is refused (conditional write on the version).

Why this is safe on one machine: the token check and the write happen under the same
exclusive lock of the run (a thread lock in memory, an OS file lock on disk), and a
takeover takes that lock too. A late writer therefore either finishes its write before
the takeover or is refused after it, whatever the clocks say. Clocks only decide *when*
a lease expires (liveness):

- the coordinator dates leases with ``clock`` (wall clock, ``time.time``), shared by all
  the processes of the host; a wall-clock jump forward ends leases early (the old holder
  is then fenced off, never corrupted), a jump backward makes a crashed holder's lease
  last longer before a takeover;
- the worker itself (:class:`LeaseKeeper`) measures its own deadline with a monotonic
  clock (``monotonic``) started *before* each acquire or renewal, so it stops before
  the coordinator considers its lease expired.

Implementations: :class:`MemoryRunCoordinator` (one process, tests),
:class:`~petri_decide.persistence.file_coordinator.FileRunCoordinator` (processes of one
host sharing a local folder; **not** a distributed lock). Without a coordinator, the
orchestrator keeps the 0.8.1 behavior: the store's run lock (:class:`StoreClaimCoordinator`).
"""

from __future__ import annotations

import contextlib
import math
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Protocol, runtime_checkable

from ..errors import FencedOffError, LeaseLostError, PetriDecideError, RunLockedError
from .store import CheckpointStore, SupportsClaims, check_run_id, locked_message

# Runs in progress in this process, per checkpoint store (None: without store).
_ACTIVE_RUNS: set[tuple[int | None, str]] = set()
_ACTIVE_RUNS_LOCK = threading.Lock()

__all__ = [
    "DEFAULT_LEASE_TTL",
    "Lease",
    "LeaseKeeper",
    "MemoryRunCoordinator",
    "RunCoordinator",
    "StoreClaimCoordinator",
    "check_ttl",
]

DEFAULT_LEASE_TTL = 30.0
"""Default time to live of a run's lease, in seconds (renewed every third of it)."""


@dataclass(frozen=True)
class Lease:
    """A worker's lease on a run.

    Attributes:
        run_id: the run.
        token: fencing token, strictly increasing per run (1 for the first lease).
        owner: random identifier of this acquisition (a lease cannot be forged by
            guessing a token).
        expires_at: expiry, on the coordinator's clock (seconds).
        ttl: time to live requested, in seconds.
    """

    run_id: str
    token: int
    owner: str
    expires_at: float
    ttl: float


@runtime_checkable
class RunCoordinator(Protocol):
    """Exclusive, expiring and fenced ownership of runs (ADR 0003).

    A coordinator may also define ``monotonic`` (a monotonic clock, seconds), used by the
    worker for its own deadline; ``time.monotonic`` otherwise.
    """

    def acquire(self, run_id: str, ttl: float) -> Lease:
        """New lease with the next token; :class:`RunLockedError` if a live lease exists."""
        ...

    def renew(self, lease: Lease) -> Lease:
        """Lease extended by its TTL; :class:`LeaseLostError` if expired or replaced."""
        ...

    def release(self, lease: Lease) -> None:
        """Give the lease back (harmless twice); :class:`FencedOffError` if it is not current."""
        ...

    def fenced(
        self, lease: Lease, *, generation: int | None = None
    ) -> contextlib.AbstractContextManager[None]:
        """Context of a durable write of the run, refused unless ``lease`` is current and live.

        ``generation`` (checkpoints): refused unless newer than the last one written for
        the run (``1`` starts a new run). The generation is recorded only when the block
        exits without error.
        """
        ...


def check_ttl(ttl: float, name: str = "ttl") -> float:
    """``ttl`` as a float, or ``ValueError`` unless it is a positive finite number."""
    value = float(ttl)
    if not (value > 0 and math.isfinite(value)):
        raise ValueError(f"{name} must be a positive finite number of seconds, not {ttl!r}")
    return value


@dataclass
class _Record:
    """Coordinator state of one run (memory, or read from its files)."""

    token: int = 0
    owner: str = ""
    expires_at: float = 0.0
    released: bool = True
    generation: int | None = None

    def live(self, now: float) -> bool:
        return self.token > 0 and not self.released and now < self.expires_at


def _verify(record: _Record, lease: Lease, now: float, generation: int | None = None) -> None:
    """Raise unless ``lease`` is the current, live lease of its run (and the generation new)."""
    run_id = lease.run_id
    if record.token > lease.token:
        raise FencedOffError(
            f"run {run_id!r}: lease token {lease.token} is not the current lease; a newer "
            f"lease (token {record.token}) took the run over: nothing was written"
        )
    if record.token != lease.token or record.owner != lease.owner:
        raise FencedOffError(
            f"run {run_id!r}: lease token {lease.token} is not the current lease "
            f"(current token {record.token}): nothing was written"
        )
    if record.released:
        raise LeaseLostError(f"run {run_id!r}: lease token {lease.token} was released")
    if now >= record.expires_at:
        raise LeaseLostError(
            f"run {run_id!r}: lease token {lease.token} expired: stopped before writing"
        )
    if (
        generation is not None
        and generation != 1
        and record.generation is not None
        and generation <= record.generation
    ):
        raise FencedOffError(
            f"run {run_id!r}: generation {generation} is not newer than the last one "
            f"written ({record.generation}): nothing was written"
        )


def _take(record: _Record, run_id: str, ttl: float, now: float) -> Lease:
    """Next lease of ``record`` (modified in place); ``RunLockedError`` if one is live."""
    if record.live(now):
        raise RunLockedError(locked_message(run_id, f"lease token {record.token}"))
    record.token += 1
    record.owner = secrets.token_hex(8)
    record.expires_at = now + ttl
    record.released = False
    return Lease(run_id, record.token, record.owner, record.expires_at, ttl)


def _extend(record: _Record, lease: Lease, now: float) -> Lease:
    """``lease`` renewed by its TTL (``record`` modified in place), or the lease error."""
    _verify(record, lease, now)
    record.expires_at = now + lease.ttl
    return replace(lease, expires_at=record.expires_at)


def _give_back(record: _Record, lease: Lease) -> bool:
    """Release ``lease`` in ``record``; False if it was already released (nothing to do)."""
    if record.token == lease.token and record.owner == lease.owner:
        if record.released:
            return False
        record.released = True
        return True
    _verify(record, lease, -math.inf)  # raises FencedOffError
    return False  # pragma: no cover (verify always raises here)


class MemoryRunCoordinator:
    """Coordinator of the runs of one process (tests, a single worker process).

    Args:
        clock: clock dating the leases (seconds; manual clock in tests).
        monotonic: clock of the worker's own deadline (see :class:`LeaseKeeper`).
    """

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.clock = clock
        self.monotonic = monotonic
        self._records: dict[str, _Record] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._lock = threading.Lock()

    @contextmanager
    def _run(self, run_id: str) -> Iterator[_Record]:
        with self._lock:
            lock = self._locks.setdefault(check_run_id(run_id), threading.Lock())
        with lock:
            yield self._records.setdefault(run_id, _Record())

    def acquire(self, run_id: str, ttl: float) -> Lease:
        """See :meth:`RunCoordinator.acquire`."""
        ttl = check_ttl(ttl)
        with self._run(run_id) as record:
            return _take(record, run_id, ttl, self.clock())

    def renew(self, lease: Lease) -> Lease:
        """See :meth:`RunCoordinator.renew`."""
        with self._run(lease.run_id) as record:
            return _extend(record, lease, self.clock())

    def release(self, lease: Lease) -> None:
        """See :meth:`RunCoordinator.release`."""
        with self._run(lease.run_id) as record:
            _give_back(record, lease)

    @contextmanager
    def fenced(self, lease: Lease, *, generation: int | None = None) -> Iterator[None]:
        """See :meth:`RunCoordinator.fenced`."""
        with self._run(lease.run_id) as record:
            _verify(record, lease, self.clock(), generation)
            yield
            if generation is not None:
                record.generation = generation


class StoreClaimCoordinator:
    """The 0.8.1 run lock, seen as a coordinator (used when no coordinator is given).

    Exclusivity comes from the store's claim (:class:`SupportsClaims`: an OS file lock
    held as long as the process lives for :class:`FileCheckpointStore`) and from a
    registry of the runs in progress in this process. Leases never expire and are not
    fenced across processes: there is no token shared between processes. This keeps the
    behavior and the messages of 0.8.1; the ``production-strict`` profile asks for a real
    coordinator (``checkpoints_without_coordinator``).
    """

    def __init__(self, store: CheckpointStore | None) -> None:
        self.store = store
        self._tokens: dict[str, Lease] = {}

    def _key(self, run_id: str) -> tuple[int | None, str]:
        return (None if self.store is None else id(self.store), run_id)

    def acquire(self, run_id: str, ttl: float) -> Lease:  # noqa: ARG002 (protocol)
        """Claim the run (``ttl`` is not used: the claim lasts until released)."""
        key = self._key(run_id)
        with _ACTIVE_RUNS_LOCK:
            if key in _ACTIVE_RUNS:
                raise RunLockedError(locked_message(run_id, "in this process"))
            _ACTIVE_RUNS.add(key)
        try:
            if isinstance(self.store, SupportsClaims):
                self.store.claim(run_id)
        except BaseException:
            with _ACTIVE_RUNS_LOCK:
                _ACTIVE_RUNS.discard(key)
            raise
        lease = Lease(run_id, 1, secrets.token_hex(8), math.inf, math.inf)
        self._tokens[run_id] = lease
        return lease

    def renew(self, lease: Lease) -> Lease:
        """Nothing to renew: the claim does not expire."""
        self._current(lease)
        return lease

    def release(self, lease: Lease) -> None:
        """Release the claim (harmless twice)."""
        if self._tokens.get(lease.run_id) is None:
            return
        self._current(lease)
        del self._tokens[lease.run_id]
        try:
            if isinstance(self.store, SupportsClaims):
                self.store.release(lease.run_id)
        finally:
            with _ACTIVE_RUNS_LOCK:
                _ACTIVE_RUNS.discard(self._key(lease.run_id))

    @contextmanager
    def fenced(
        self,
        lease: Lease,
        *,
        generation: int | None = None,  # noqa: ARG002 (protocol: no version kept here)
    ) -> Iterator[None]:
        """Checks that this process still holds the claim (no cross-process token)."""
        self._current(lease)
        yield

    def _current(self, lease: Lease) -> None:
        if self._tokens.get(lease.run_id) != lease:
            raise FencedOffError(f"run {lease.run_id!r}: this claim is no longer held")


class LeaseKeeper:
    """A worker's lease on one run: acquired at creation, renewed, checked, released.

    - :meth:`check` is called before every audit event, executor or reviewer call and
      durable write: it renews the lease once half of it has elapsed, and raises
      :class:`LeaseLostError` once the lease is lost (renewal refused or failed, or local
      deadline passed). Once lost, it stays lost: the worker stops before its next
      durable write or external effect.
    - a background thread renews every third of the TTL during a long step (an executor
      call longer than the lease); a failed renewal only marks the lease lost, and the
      worker stops at its next check.

    Args:
        coordinator: the run coordinator.
        run_id: the run.
        ttl: time to live of the lease, in seconds.
        background: renew in a background thread (default; off in unit tests).
    """

    def __init__(
        self, coordinator: RunCoordinator, run_id: str, ttl: float, *, background: bool = True
    ) -> None:
        self.coordinator = coordinator
        self.run_id = run_id
        self._monotonic: Callable[[], float] = getattr(coordinator, "monotonic", time.monotonic)
        self._lock = threading.RLock()
        self._lost: str | None = None
        self._closed = False
        started = self._monotonic()
        self.lease = coordinator.acquire(run_id, ttl)
        self._renewed = started
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        if background and math.isfinite(self.lease.expires_at):
            self._thread = threading.Thread(
                target=self._renew_in_background, name="petri-lease", daemon=True
            )
            self._thread.start()

    @property
    def leased(self) -> bool:
        """False for the 0.8.1 run lock seen as a coordinator (``StoreClaimCoordinator``)."""
        return not isinstance(self.coordinator, StoreClaimCoordinator)

    @property
    def _deadline(self) -> float:
        return self._renewed + self.lease.ttl

    def check(self) -> None:
        """Raise :class:`LeaseLostError` if the lease is lost; renew it past half its TTL."""
        with self._lock:
            if self._lost is not None:
                raise LeaseLostError(self._lost)
            if not math.isfinite(self.lease.ttl):
                return
            now = self._monotonic()
            if now >= self._deadline:
                self._lose(f"lease token {self.lease.token} expired")
            if now - self._renewed >= self.lease.ttl / 2:
                self._renew()

    @contextmanager
    def fenced(self, generation: int | None = None) -> Iterator[None]:
        """Durable write of the run under the lease (see :meth:`RunCoordinator.fenced`)."""
        self.check()
        try:
            with self.coordinator.fenced(self.lease, generation=generation):
                yield
        except LeaseLostError as exc:
            with self._lock:
                if self._lost is None:
                    self._lost = _stopped(self.run_id, str(exc))
            raise

    def close(self) -> None:
        """Stop renewing and release the lease (nothing to release once it is lost)."""
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join()
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._lost is not None:
                return
            with contextlib.suppress(LeaseLostError):
                self.coordinator.release(self.lease)

    def _renew(self) -> None:
        started = self._monotonic()
        try:
            self.lease = self.coordinator.renew(self.lease)
        except Exception as exc:  # noqa: BLE001 (any failure loses the lease)
            # Messages of the library's errors carry no content; others: type only.
            reason = str(exc) if isinstance(exc, PetriDecideError) else type(exc).__name__
            self._lose(f"renewal failed: {reason}")
        self._renewed = started

    def _lose(self, reason: str) -> None:
        self._lost = _stopped(self.run_id, reason)
        raise LeaseLostError(self._lost)

    def _renew_in_background(self) -> None:
        while not self._stop.wait(self.lease.ttl / 3):
            with self._lock:
                if self._lost is not None or self._closed:
                    return
                try:
                    self._renew()
                except LeaseLostError:
                    return


def _stopped(run_id: str, reason: str) -> str:
    return (
        f"run {run_id!r}: lease lost ({reason}); stopped before the next durable write "
        "or external effect. Another worker may own the run: resume it there"
    )
