"""Storage of run checkpoints.

The net's **marking**, plus the task's data, is the complete state of a run: exactly
what is saved after each step. An interrupted run (crash, restart) resumes at the last
validated step with ``Orchestrator.resume(run_id)``.

*At least once* semantics: the step in progress at the time of the crash is replayed; an
executor that produces an external side effect must therefore be idempotent.

**Exclusivity.** A given ``run_id`` only runs once at a time: the orchestrator
*claims* it (``claim``) before any processing and releases it (``release``) at the end.
``FileCheckpointStore`` uses an OS file lock (``<run_id>.lock``), released automatically
by the OS if the process dies: no orphan lock after a crash, resumption stays possible.
A custom store can implement ``claim``/``release`` (:class:`SupportsClaims`) for
exclusivity across machines; otherwise, exclusivity is guaranteed within the process
only.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import math
import os
import re
import socket
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import IO, Any, Protocol, runtime_checkable

from .._fs import fsync_directory, open_private, restrict
from ..errors import CheckpointError, RunLockedError

__all__ = [
    "CheckpointStore",
    "FileCheckpointStore",
    "MemoryCheckpointStore",
    "SupportsClaims",
    "SupportsPurge",
    "check_run_id",
    "locked_message",
    "parse_duration",
]

# Platform read at run time (not at import): tests simulate Windows by replacing this
# flag and the ``msvcrt`` module.
_WINDOWS = sys.platform == "win32"
# Byte locked on Windows: far from the content, so that other processes can read the
# holder (msvcrt.locking forbids reading the locked region).
_LOCK_OFFSET = 1 << 30
_REPLACE_ATTEMPTS = 5

_RUN_ID = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
# Device names reserved by Windows, even followed by an extension (CON.json...).
_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def check_run_id(run_id: str) -> str:
    """Validate a run identifier (safe as a file name).

    Args:
        run_id: identifier to validate (1 to 128 characters among letters, digits, ``_``,
            ``-``, ``.``; no name reserved by Windows).
    """
    if not _RUN_ID.match(run_id):
        raise CheckpointError(f"invalid run identifier: {run_id!r}")
    if run_id.split(".", 1)[0].upper() in _RESERVED:
        raise CheckpointError(
            f"invalid run identifier: {run_id!r} (name reserved by Windows, refused "
            "everywhere so that checkpoints stay portable)"
        )
    return run_id


_DURATION_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(value: str | float | timedelta) -> float:
    """Convert a duration to seconds.

    Accepts a ``timedelta``, a number of seconds, or ``"30d"``, ``"12h"``, ``"45m"``,
    ``"3600s"``; raises a clear ``ValueError`` otherwise (negative duration included).

    Example:
        >>> parse_duration("30d"), parse_duration("12h"), parse_duration(90)
        (2592000.0, 43200.0, 90.0)
    """
    if isinstance(value, timedelta):
        seconds = value.total_seconds()
    elif isinstance(value, bool):
        raise ValueError(f"invalid duration {value!r}")
    elif isinstance(value, int | float):
        seconds = float(value)
    elif isinstance(value, str):
        text = value.strip().lower()
        unit = text[-1:] if text[-1:] in _DURATION_UNITS else "s"
        number = text[:-1] if text[-1:] in _DURATION_UNITS else text
        try:
            seconds = float(number) * _DURATION_UNITS[unit]
        except ValueError:
            raise ValueError(
                f"invalid duration {value!r} (examples: 30d, 12h, 45m, 3600s)"
            ) from None
    else:
        raise ValueError(f"invalid duration {value!r}")
    if seconds < 0 or math.isnan(seconds):
        raise ValueError(f"invalid duration {value!r}: negative")
    return seconds


def _seconds(older_than: float | timedelta) -> float:
    seconds = older_than.total_seconds() if isinstance(older_than, timedelta) else older_than
    if seconds < 0:
        raise ValueError("older_than must be positive or zero")
    return float(seconds)


def _purgeable(state: dict[str, Any] | None, finished_only: bool) -> bool:
    return state is not None and (not finished_only or bool(state.get("finished")))


@runtime_checkable
class SupportsPurge(Protocol):
    """Store able to delete old checkpoints (retention)."""

    def purge(self, older_than: float | timedelta = 0, *, finished_only: bool = True) -> list[str]:
        """Delete the checkpoints older than ``older_than``; return their run_id."""
        ...


@runtime_checkable
class CheckpointStore(Protocol):
    """Contract of a checkpoint store."""

    def save(self, run_id: str, state: dict[str, Any]) -> None:
        """Save (or replace) the state of the run."""
        ...

    def load(self, run_id: str) -> dict[str, Any] | None:
        """State of the run, or ``None`` if it is unknown."""
        ...

    def delete(self, run_id: str) -> None:
        """Delete the state of the run (no error if it does not exist)."""
        ...

    def list_runs(self) -> list[str]:
        """Identifiers of the saved runs."""
        ...


@runtime_checkable
class SupportsClaims(Protocol):
    """Exclusive claim of a ``run_id`` (optional for a custom store)."""

    def claim(self, run_id: str) -> None:
        """Claim the run or raise :class:`~petri_decide.errors.RunLockedError` if it is taken.

        A claim whose holder has disappeared (stopped process) must be taken over.
        """
        ...

    def release(self, run_id: str) -> None:
        """Release the claim (no error if it is not held)."""
        ...


def locked_message(run_id: str, holder: str = "") -> str:
    """Error message of a run already in progress, with what to do."""
    where = f" ({holder})" if holder else ""
    return (
        f"run {run_id!r} already running{where}: nothing was executed. "
        "Wait for the other execution to finish; if it was interrupted, resume the run "
        "with resume() (or `petri-decide resume`)"
    )


class MemoryCheckpointStore:
    """In-memory checkpoints (tests).

    Args:
        clock: clock (seconds) that dates the saves, used by the purge.
    """

    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        self._states: dict[str, str] = {}
        self._saved_at: dict[str, float] = {}
        self._claims: set[str] = set()
        self._lock = threading.Lock()
        self._clock = clock

    def claim(self, run_id: str) -> None:
        """Claim the run in this store (exclusive across threads)."""
        with self._lock:
            if check_run_id(run_id) in self._claims:
                raise RunLockedError(locked_message(run_id, "in this process"))
            self._claims.add(run_id)

    def release(self, run_id: str) -> None:
        """Release the claim."""
        with self._lock:
            self._claims.discard(run_id)

    def save(self, run_id: str, state: dict[str, Any]) -> None:
        """Deep copy through JSON: the stored state no longer moves afterwards."""
        payload = json.dumps(state)
        with self._lock:
            self._states[check_run_id(run_id)] = payload
            self._saved_at[run_id] = self._clock()

    def load(self, run_id: str) -> dict[str, Any] | None:
        """Read the state back."""
        with self._lock:
            payload = self._states.get(check_run_id(run_id))
        return None if payload is None else dict(json.loads(payload))

    def delete(self, run_id: str) -> None:
        """Delete the state."""
        with self._lock:
            self._states.pop(check_run_id(run_id), None)
            self._saved_at.pop(run_id, None)

    def purge(self, older_than: float | timedelta = 0, *, finished_only: bool = True) -> list[str]:
        """Delete the runs (finished ones, by default) saved more than ``older_than`` ago.

        Runs in progress (claimed) are never deleted.
        """
        limit = self._clock() - _seconds(older_than)
        purged: list[str] = []
        with self._lock:
            for run_id in sorted(self._states):
                if run_id in self._claims or self._saved_at.get(run_id, 0.0) > limit:
                    continue
                if _purgeable(json.loads(self._states[run_id]), finished_only):
                    del self._states[run_id]
                    self._saved_at.pop(run_id, None)
                    purged.append(run_id)
        return purged

    def list_runs(self) -> list[str]:
        """Sorted identifiers."""
        with self._lock:
            return sorted(self._states)


class FileCheckpointStore:
    """One JSON file per run, written atomically (temporary file then rename).

    **Permissions** (0.7.0): the folder is created ``0o700`` and an existing folder with
    broader permissions is tightened to it (POSIX); checkpoints and lock files are
    ``0o600``. ``private=False`` leaves an existing folder as it is (shared on purpose
    with a group) and creates a new one with the umask, as in 0.6.

    Args:
        directory: checkpoint directory (created if needed); preferably on a local disk.
        private: owner-only folder (default).
    """

    def __init__(self, directory: str | Path, *, private: bool = True) -> None:
        self.directory = Path(directory)
        self.private = private
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700 if private else 0o777)
        if private:
            restrict(self.directory, 0o700)
        self._held: dict[str, IO[str]] = {}
        self._held_lock = threading.Lock()

    def _path(self, run_id: str) -> Path:
        return self.directory / f"{check_run_id(run_id)}.json"

    # -- exclusive claim -------------------------------------------------------------

    def _lock_path(self, run_id: str) -> Path:
        return self.directory / f"{check_run_id(run_id)}.lock"

    def claim(self, run_id: str) -> None:
        """Claim the run with an OS file lock (``<run_id>.lock``).

        Exclusive across threads and across processes sharing the directory. The OS
        releases the lock if the process dies: a ``.lock`` file left after a crash
        therefore does not prevent resumption.
        """
        path = self._lock_path(run_id)
        with self._held_lock:
            if run_id in self._held:
                raise RunLockedError(locked_message(run_id, "in this process"))
            while True:
                stream = open_private(path, 0o600, "a+")
                try:
                    _try_lock(stream)
                except BlockingIOError:
                    holder = _read_holder(path)
                    stream.close()
                    raise RunLockedError(locked_message(run_id, holder)) from None
                except BaseException:
                    stream.close()
                    raise
                # The file may have been deleted (release) between opening and locking.
                try:
                    same = os.fstat(stream.fileno()).st_ino == path.stat().st_ino
                except FileNotFoundError:
                    same = False
                if same:
                    break
                stream.close()
            stream.seek(0)
            stream.truncate()
            stream.write(
                json.dumps(
                    {
                        "pid": os.getpid(),
                        "host": socket.gethostname(),
                        "since": time.strftime("%Y-%m-%d %H:%M:%S %z"),
                    }
                )
            )
            stream.flush()
            self._held[run_id] = stream

    def release(self, run_id: str) -> None:
        """Release the claim (deletes the ``.lock`` file then gives the lock back)."""
        with self._held_lock:
            stream = self._held.pop(run_id, None)
            if stream is None:
                return
            if _WINDOWS:
                # Windows refuses to delete an open file: the lock is given back first; if
                # another process reopened the file in the meantime, the deletion fails
                # harmlessly (it reuses it).
                stream.close()
                with contextlib.suppress(OSError):
                    self._lock_path(run_id).unlink()
                return
            with contextlib.suppress(OSError):
                self._lock_path(run_id).unlink()
            stream.close()  # gives the OS lock back

    def save(self, run_id: str, state: dict[str, Any]) -> None:
        """Write the state without ever leaving a half-written file.

        Synced temporary file (``fsync``), atomic rename (``os.replace``), then ``fsync``
        of the directory: after returning, the state survives a power cut.
        """
        target = self._path(run_id)
        handle, temporary = tempfile.mkstemp(dir=self.directory, prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(state, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            _replace(temporary, target)
            fsync_directory(self.directory)  # the rename itself survives a power cut
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def load(self, run_id: str) -> dict[str, Any] | None:
        """Read the state back; raises :class:`CheckpointError` if the file is unreadable."""
        path = self._path(run_id)
        if not path.exists():
            return None
        try:
            return dict(json.loads(path.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError) as exc:
            raise CheckpointError(
                f"unreadable checkpoint for {run_id!r}: {type(exc).__name__}"
            ) from None

    def delete(self, run_id: str) -> None:
        """Delete the run's file."""
        self._path(run_id).unlink(missing_ok=True)

    def list_runs(self) -> list[str]:
        """Sorted identifiers."""
        return sorted(
            p.stem for p in self.directory.glob("*.json") if not p.name.startswith(".tmp-")
        )

    def purge(
        self,
        older_than: float | timedelta = 0,
        *,
        finished_only: bool = True,
        now: float | None = None,
    ) -> list[str]:
        """Delete the checkpoints (of finished runs, by default) older than ``older_than``.

        The age is that of the last save (file date). A run in progress (``.lock`` lock
        held) is never deleted; an unreadable checkpoint is only deleted with
        ``finished_only=False``. Returns the deleted ``run_id``.
        """
        limit = (time.time() if now is None else now) - _seconds(older_than)
        purged: list[str] = []
        for run_id in self.list_runs():
            path = self._path(run_id)
            try:
                if path.stat().st_mtime > limit:
                    continue
            except FileNotFoundError:
                continue
            try:
                self.claim(run_id)
            except RunLockedError:
                continue  # in progress
            try:
                try:
                    state = self.load(run_id)
                except CheckpointError:
                    state = None if finished_only else {}
                if _purgeable(state, finished_only):
                    self.delete(run_id)
                    purged.append(run_id)
            finally:
                self.release(run_id)
        if purged:
            fsync_directory(self.directory)
        return purged


def _try_lock(stream: IO[str]) -> None:
    """Non-blocking exclusive lock; ``BlockingIOError`` if it is already taken.

    POSIX: ``fcntl.flock`` on the whole file. Windows: ``msvcrt.locking`` on a byte at
    ``_LOCK_OFFSET`` (beyond the content); the OS gives the lock back when the file is
    closed or the process dies, like ``flock``.
    """
    if _WINDOWS:
        msvcrt: Any = importlib.import_module("msvcrt")
        fd = stream.fileno()
        try:
            os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise BlockingIOError(str(exc)) from None
        finally:
            stream.seek(0)
    else:
        fcntl: Any = importlib.import_module("fcntl")
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _replace(source: str, target: Path) -> None:
    """Atomically rename ``source`` to ``target`` (``os.replace``).

    On Windows, retries briefly if the target is open elsewhere (concurrent reader,
    antivirus, indexing), which raises ``PermissionError`` there.
    """
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            Path(source).replace(target)
            return
        except PermissionError:
            if not _WINDOWS or attempt == _REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(0.05 * 2**attempt)


def _read_holder(path: Path) -> str:
    """Holder of a lock, from the file's content (diagnosis only)."""
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        return f"process {info['pid']} on host {info['host']}, since {info['since']}"
    except (OSError, ValueError, KeyError, TypeError):
        return ""
