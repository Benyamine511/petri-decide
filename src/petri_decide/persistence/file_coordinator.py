"""File run coordinator: leases and fencing tokens in a local folder (one host, ADR 0003).

Per run, three small files in the folder:

- ``<run_id>.fence``: the last fencing token handed out. Written at each acquire with
  ``fsync`` of the file and of the folder before the lease is returned, so tokens keep
  increasing across restarts and power cuts.
- ``<run_id>.lease``: the current lease (token, owner, expiry, released) and the last
  generation written. Replaced by an atomic rename **without** ``fsync``: after a
  power cut it may be missing, torn or older. It is then read as "no live lease" (no
  process survived the power cut) and its generation as unknown or older, which only
  makes the generation check less strict; the token still comes from the ``.fence`` file.
- ``<run_id>.mutex``: OS lock (``flock`` on POSIX, ``msvcrt.locking`` on Windows)
  held during each operation, including the whole durable write under
  :meth:`FileRunCoordinator.fenced`: a takeover waits for a write in progress, and a
  write after a takeover is refused.

This is a single-host coordinator: OS locks on network file systems are not reliable,
and this folder must be on a local disk shared by the processes of one machine. It is
not a distributed lock. See ADR 0003 for the choice of files over SQLite (measured).
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .._fs import fsync_directory, open_private, restrict
from ..errors import CheckpointError, RunLockedError
from .coordination import Lease, _extend, _give_back, _Record, _take, _verify, check_ttl
from .store import _replace, _try_lock, check_run_id

__all__ = ["LEASE_FORMAT", "FileRunCoordinator"]

LEASE_FORMAT = "petri-decide/run-lease@1"
"""Format of the ``.fence`` and ``.lease`` files (a future version is refused)."""

_POLL = 0.002


class FileRunCoordinator:
    """Coordinator of the runs of the processes of one host, in a local folder.

    Args:
        directory: folder of the lease files (created ``0o700``); local disk only.
        clock: wall clock dating the leases, shared by the host's processes
            (``time.time``; manual clock in tests). See ADR 0003 on clock jumps.
        monotonic: clock of the worker's own deadline (see
            :class:`~petri_decide.persistence.coordination.LeaseKeeper`).
        lock_timeout: seconds to wait for the lock of a run held by another operation
            (a write in progress); then :class:`RunLockedError`.
    """

    def __init__(
        self,
        directory: str | Path,
        *,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        lock_timeout: float = 10.0,
    ) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        restrict(self.directory, 0o700)
        self.clock = clock
        self.monotonic = monotonic
        self.lock_timeout = check_ttl(lock_timeout, "lock_timeout")

    # -- public operations -------------------------------------------------------------

    def acquire(self, run_id: str, ttl: float) -> Lease:
        """See :meth:`~petri_decide.persistence.coordination.RunCoordinator.acquire`."""
        ttl = check_ttl(ttl)
        with self._run(run_id) as record:
            lease = _take(record, run_id, ttl, self.clock())
            self._write(run_id, "fence", {"token": record.token}, durable=True)
            self._save(run_id, record)
            return lease

    def renew(self, lease: Lease) -> Lease:
        """See :meth:`~petri_decide.persistence.coordination.RunCoordinator.renew`."""
        with self._run(lease.run_id) as record:
            renewed = _extend(record, lease, self.clock())
            self._save(lease.run_id, record)
            return renewed

    def release(self, lease: Lease) -> None:
        """See :meth:`~petri_decide.persistence.coordination.RunCoordinator.release`."""
        with self._run(lease.run_id) as record:
            if _give_back(record, lease):
                self._save(lease.run_id, record)

    @contextmanager
    def fenced(self, lease: Lease, *, generation: int | None = None) -> Iterator[None]:
        """See :meth:`~petri_decide.persistence.coordination.RunCoordinator.fenced`."""
        with self._run(lease.run_id) as record:
            _verify(record, lease, self.clock(), generation)
            yield
            if generation is not None:
                record.generation = generation
                self._save(lease.run_id, record)

    # -- files -----------------------------------------------------------------------

    def _path(self, run_id: str, suffix: str) -> Path:
        return self.directory / f"{check_run_id(run_id)}.{suffix}"

    @contextmanager
    def _run(self, run_id: str) -> Iterator[_Record]:
        """The run's record, read and modified under its OS lock."""
        stream = open_private(self._path(run_id, "mutex"), 0o600, "a+")
        try:
            deadline = time.monotonic() + self.lock_timeout
            while True:
                try:
                    _try_lock(stream)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise RunLockedError(
                            f"run {run_id!r}: its lease file stayed locked for "
                            f"{self.lock_timeout:g} s (a write in progress?): nothing was done"
                        ) from None
                    time.sleep(_POLL)
            yield self._read(run_id)
        finally:
            stream.close()  # gives the OS lock back

    def _read(self, run_id: str) -> _Record:
        fence = self._load(run_id, "fence", strict=True)
        lease = self._load(run_id, "lease", strict=False) or {}
        fenced = _int_or_none(fence.get("token")) if fence else None
        leased = _int_or_none(lease.get("token"))
        token = max(fenced or 0, leased or 0)
        try:
            if leased != token or token == 0:
                raise KeyError("token")  # lease record missing, torn or behind (power cut)
            return _Record(
                token=token,
                owner=str(lease["owner"]),
                expires_at=float(lease["expires_at"]),
                released=bool(lease["released"]),
                generation=_int_or_none(lease.get("generation")),
            )
        except (KeyError, TypeError, ValueError):
            # No live lease (no process survived what damaged it); the token is kept.
            return _Record(token=token, generation=_int_or_none(lease.get("generation")))

    def _load(self, run_id: str, suffix: str, *, strict: bool) -> dict[str, Any] | None:
        path = self._path(run_id, suffix)
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (ValueError, OSError) as exc:
            if not strict:
                return None
            raise CheckpointError(
                f"unreadable token file of run {run_id!r} ({path.name}): {type(exc).__name__}"
            ) from None
        if not isinstance(value, dict) or value.get("format") != LEASE_FORMAT:
            if not strict and not (isinstance(value, dict) and "format" in value):
                return None
            raise CheckpointError(
                f"{path.name}: unknown lease format (expected {LEASE_FORMAT}): written by "
                "another version of petri-decide?"
            )
        return value

    def _save(self, run_id: str, record: _Record) -> None:
        """Rewrite the lease record in place, under the run's lock, without ``fsync``.

        A record torn by a process killed while writing it, or lost in a power cut, is
        read as "no live lease" (its writer is gone) and keeps the token of the
        ``.fence`` file: in place is enough, and cheaper than a rename (measured, ADR 0003).
        """
        payload = json.dumps(
            {
                "format": LEASE_FORMAT,
                "format_version": 1,
                "token": record.token,
                "owner": record.owner,
                "expires_at": record.expires_at,
                "released": record.released,
                "generation": record.generation,
            }
        ).encode("utf-8")
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0)
        handle = os.open(self._path(run_id, "lease"), flags, 0o600)
        try:
            os.write(handle, payload)
            os.ftruncate(handle, len(payload))
        finally:
            os.close(handle)

    def _write(self, run_id: str, suffix: str, fields: dict[str, Any], *, durable: bool) -> None:
        target = self._path(run_id, suffix)
        handle, temporary = tempfile.mkstemp(dir=self.directory, prefix=".tmp-", suffix=suffix)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump({"format": LEASE_FORMAT, "format_version": 1, **fields}, stream)
                stream.flush()
                if durable:
                    os.fsync(stream.fileno())
            _replace(temporary, target)
            if durable:
                fsync_directory(self.directory)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise


def _int_or_none(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return int(value)
