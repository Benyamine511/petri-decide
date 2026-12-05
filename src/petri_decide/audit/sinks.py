"""Provided audit sinks: memory, JSON Lines file, SQL database (DB-API 2.0)."""

from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import threading
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any

from .._fs import check_mode, fsync_directory, open_private
from .events import AuditEvent

__all__ = [
    "DbApiAuditSink",
    "JsonlAuditSink",
    "MemoryAuditSink",
]

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class _Closing:
    """``with sink: ...`` closes the sink on exit (0.6.0, every provided sink)."""

    def close(self) -> None:
        """Release the resources of the sink (nothing to release by default)."""

    def __enter__(self) -> Any:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


class MemoryAuditSink(_Closing):
    """Keep the events in memory (tests, interactive inspection)."""

    def __init__(self) -> None:
        self.events: list[AuditEvent] = []
        self._lock = threading.Lock()

    def emit(self, event: AuditEvent) -> None:
        """Append the event to :attr:`events`."""
        with self._lock:
            self.events.append(event)


_FSYNC_POLICIES = ("per_event", "per_run", "never")
_RUN_END_KINDS = frozenset({"run_finished"})
HEAD_FORMAT = "petri-decide/audit-head@1"
"""Format of the head kept next to a JSON Lines audit file (second round of 0.6.0)."""
HEAD_SUFFIX = ".head"
# Windows refuses to move or delete an open file: the sink closes it after each event
# there, so that log rotation works as on POSIX (0.6.1).
_KEEP_FILE_OPEN = os.name != "nt"


class JsonlAuditSink(_Closing):
    """Append one event per line to a JSON Lines file (thread-safe).

    With ``fsync=True`` (default, same as ``"per_event"``), ``emit`` returns only once the
    line is written **to disk** (``flush`` then ``os.fsync``; the directory is also
    synchronized when the file is created): an emitted event survives an abrupt stop of
    the process as well as a power cut. ``fsync="per_run"`` (0.6.0) only waits for the
    disk on ``run_finished`` (and on :meth:`close`): much faster, a power cut can lose
    the last events of the runs in progress. ``fsync=False`` (same as ``"never"``) only
    does ``flush`` (the line is handed to the system, which will write it later):
    survives a process stop but **not** a power cut or a system crash.

    The file stays open between events (0.6.0) and is closed by :meth:`close` (or
    ``with sink:``, or ``Orchestrator.close()``). If the file is moved or deleted (log
    rotation), the next event recreates it at ``path``. On Windows, which refuses to move
    an open file, it is closed after each event instead (0.6.1), so that rotation works
    the same way.

    **Head** (second round of 0.6.0, SecOps F1): ``FILE.head`` (:attr:`head_path`) holds,
    for each orchestrator instance, its last run number (``instance_seq``), that run's
    identifier and the hash of its ``run_started``; it is rewritten atomically at each
    ``run_started``. :func:`~petri_decide.verify_audit` reads it next to the file and
    reports the last runs deleted (tail truncation). Someone able to roll back **both**
    the file and its head to an earlier state is not detected: copy the head (or
    :attr:`head`) to a write-once storage if that matters. A new file (rotation) starts a
    new head.

    **Permissions** (0.7.0): the file and its head are created with ``mode`` (``0o600``:
    owner only, on POSIX), and an existing file with broader permissions is tightened to
    it on first write. ``mode=None`` keeps the behavior of 0.6 (umask, nothing changed).

    Args:
        path: JSON Lines file (created if needed, appended otherwise).
        fsync: ``True``/``"per_event"`` (default), ``"per_run"`` or
            ``False``/``"never"``.
        mode: permission bits of the file and its head (``0o600`` by default), or
            ``None``.
    """

    def __init__(
        self, path: str | Path, *, fsync: bool | str = True, mode: int | None = 0o600
    ) -> None:
        policy = ("per_event" if fsync else "never") if isinstance(fsync, bool) else fsync
        if policy not in _FSYNC_POLICIES:
            raise ValueError(
                f"fsync must be True, False, 'per_event', 'per_run' or 'never', not {fsync!r}"
            )
        self.mode = check_mode(mode, "JsonlAuditSink")
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fsync_policy: str = policy
        """``"per_event"``, ``"per_run"`` or ``"never"``."""
        self.fsync = policy != "never"
        self._lock = threading.Lock()
        self._handle: Any = None
        self._identity: tuple[int, int] | None = None
        self.head_path = self.path.with_name(self.path.name + HEAD_SUFFIX)
        """Head of the file (see the class)."""
        self._head: dict[str, dict[str, Any]] | None = None

    def _file(self) -> tuple[Any, bool]:
        """Open handle on ``path`` (reopened after a rotation) and whether it was created."""
        try:
            stat = self.path.stat()
        except FileNotFoundError:
            stat = None
        if self._handle is not None and (
            stat is None or (stat.st_dev, stat.st_ino) != self._identity
        ):
            self._handle.close()
            self._handle = None
        created = False
        if self._handle is None:
            created = stat is None
            self._handle = self._open(self.path, "a")
            fresh = os.fstat(self._handle.fileno())
            self._identity = (fresh.st_dev, fresh.st_ino)
        return self._handle, created

    def _open(self, path: Path, text_mode: str) -> Any:
        if self.mode is None:
            return path.open(text_mode, encoding="utf-8", newline="\n")
        return open_private(path, self.mode, text_mode)

    @property
    def head(self) -> dict[str, Any]:
        """Current head (``{"format": ..., "instances": {...}}``), to export if needed."""
        with self._lock:
            return {"format": HEAD_FORMAT, "instances": dict(self._load_head())}

    def emit(self, event: AuditEvent) -> None:
        """Write the event (to disk according to ``fsync``, see the class)."""
        line = json.dumps(event.to_dict(), ensure_ascii=False, sort_keys=True)
        with self._lock:
            handle, created = self._file()
            if created:
                self._head = {}  # new file (first one or rotation): new head
            handle.write(line + "\n")
            handle.flush()
            policy = self.fsync_policy
            if policy == "per_event" or (policy == "per_run" and event.kind in _RUN_END_KINDS):
                os.fsync(handle.fileno())
            if policy != "never" and created:
                fsync_directory(self.path.parent)
            if not _KEEP_FILE_OPEN:
                self._handle = None
                handle.close()
            self._advance_head(event)

    def _load_head(self) -> dict[str, dict[str, Any]]:
        """Head in memory, read from :attr:`head_path` the first time (appended file)."""
        if self._head is None:
            self._head = {}
            with contextlib.suppress(OSError, ValueError):
                saved = json.loads(self.head_path.read_text(encoding="utf-8"))
                if isinstance(saved, dict) and saved.get("format") == HEAD_FORMAT:
                    instances = saved.get("instances")
                    if isinstance(instances, dict):
                        self._head = dict(instances)
        return self._head

    def _advance_head(self, event: AuditEvent) -> None:
        """Record a ``run_started`` in the head and rewrite it atomically."""
        if event.kind != "run_started":
            return
        instance, number = event.extra.get("instance"), event.extra.get("instance_seq")
        if not isinstance(instance, str) or not isinstance(number, int):
            return
        head = self._load_head()
        head[instance] = {"instance_seq": number, "run_id": event.run_id, "hash": event.hash}
        temporary = self.head_path.with_name(self.head_path.name + ".tmp")
        with self._open(temporary, "w") as out:
            json.dump({"format": HEAD_FORMAT, "instances": head}, out, sort_keys=True)
            out.flush()
            if self.fsync_policy != "never":
                os.fsync(out.fileno())
        temporary.replace(self.head_path)

    def close(self) -> None:
        """Flush (to disk unless ``fsync`` is off) and close the file; reopened on demand."""
        with self._lock:
            handle, self._handle = self._handle, None
            if handle is None:
                return
            try:
                handle.flush()
                if self.fsync_policy != "never":
                    os.fsync(handle.fileno())
            finally:
                handle.close()


class DbApiAuditSink(_Closing):
    """Write the events to a SQL table through any DB-API 2.0 driver.

    ``connect`` is a connection factory (``lambda: sqlite3.connect("audit.db")``,
    ``lambda: psycopg.connect(dsn)``...). ``paramstyle``: ``"qmark"`` (``?``, SQLite) or
    ``"format"`` (``%s``, psycopg/PostgreSQL). The table is created if needed.

    Usable from several threads (``run_many``, parallel fan-out): all writes go through
    **one dedicated writer thread**, owner of the single connection. A SQLite connection
    created without ``check_same_thread=False`` therefore works too. ``emit`` stays
    synchronous: it returns once the transaction is committed and re-raises the driver's
    error in the calling thread (*fail-closed* audit).
    """

    def __init__(
        self,
        connect: Callable[[], Any],
        *,
        table: str = "petri_decide_audit",
        paramstyle: str = "qmark",
    ) -> None:
        if not _IDENTIFIER.match(table):
            raise ValueError("invalid table name")
        if paramstyle not in ("qmark", "format"):
            raise ValueError("paramstyle must be 'qmark' or 'format'")
        self._connect = connect
        self._table = table
        marker = "?" if paramstyle == "qmark" else "%s"
        self._insert = (
            f"INSERT INTO {table} (run_id, seq, ts, kind, payload) "
            f"VALUES ({marker}, {marker}, {marker}, {marker}, {marker})"
        )
        self._lock = threading.Lock()
        self._queue: queue.SimpleQueue[_Job | None] | None = None
        self._writer: threading.Thread | None = None

    # -- writer thread ----------------------------------------------------------

    def _submit(self, job: _Job) -> None:
        with self._lock:
            if self._writer is None or not self._writer.is_alive():
                self._queue = queue.SimpleQueue()
                self._writer = threading.Thread(
                    target=self._write_loop,
                    args=(self._queue,),
                    name=f"petri-decide-audit-{self._table}",
                    daemon=True,
                )
                self._writer.start()
            if self._queue is None:  # set just above; kept under python -O
                raise RuntimeError("audit writer queue missing")
            self._queue.put(job)

    def _open(self) -> Any:
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            f"CREATE TABLE IF NOT EXISTS {self._table} ("
            "run_id VARCHAR(64) NOT NULL, seq INTEGER NOT NULL, ts DOUBLE PRECISION NOT NULL, "
            "kind VARCHAR(32) NOT NULL, payload TEXT NOT NULL, PRIMARY KEY (run_id, seq))"
        )
        conn.commit()
        return conn

    def _write_loop(self, jobs: queue.SimpleQueue[_Job | None]) -> None:
        conn: Any = None
        while True:
            job = jobs.get()
            if job is None:  # close requested
                if conn is not None:
                    conn.close()
                return
            try:
                if conn is None:
                    conn = self._open()
                cursor = conn.cursor()
                cursor.execute(self._insert, job.params)
                conn.commit()
            except BaseException as exc:  # noqa: BLE001 (re-raised in the emit thread)
                if conn is not None and not _rollback(conn):
                    conn = None  # unusable connection: a new one is opened at the next emit
                job.result.set_exception(exc)
            else:
                job.result.set_result(None)

    # -- API -----------------------------------------------------------------------

    def emit(self, event: AuditEvent) -> None:
        """Insert the event and commit the transaction (blocking, from any thread)."""
        payload = json.dumps(event.to_dict(), ensure_ascii=False, sort_keys=True)
        job = _Job((event.run_id, event.seq, event.ts, event.kind, payload), Future())
        self._submit(job)
        job.result.result()

    def close(self) -> None:
        """Close the connection (in the writer thread); a later ``emit`` reopens it."""
        with self._lock:
            writer, jobs = self._writer, self._queue
            self._writer = self._queue = None
        if writer is not None and jobs is not None and writer.is_alive():
            jobs.put(None)
            writer.join()


@dataclass(frozen=True)
class _Job:
    params: tuple[Any, ...]
    result: Future[None]


def _rollback(conn: Any) -> bool:
    """Roll back the current transaction; ``False`` if the connection is unusable."""
    try:
        conn.rollback()
    except Exception:  # noqa: BLE001 (rollback impossible: connection to reopen)
        with contextlib.suppress(Exception):
            conn.close()
        return False
    return True
