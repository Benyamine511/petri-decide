"""I3: DbApiAuditSink usable from several threads (run_many, fan-out).

In 0.3.0, a single connection was shared between threads: with sqlite3 (connection bound
to the thread that created it), 7 runs out of 8 failed with run_many(concurrency=4).
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import closing

import pytest

from helpers import TEMPLATE
from petri_decide import AuditEvent, DbApiAuditSink, MemoryAuditSink, Orchestrator


def _event(run_id="r", seq=1):
    return AuditEvent(
        run_id=run_id, seq=seq, ts=0.0, kind="run_started", input_hash="h", config_hash="c"
    )


def test_run_many_with_a_plain_sqlite_factory(tmp_path):
    database = tmp_path / "audit.db"
    sink = DbApiAuditSink(lambda: sqlite3.connect(database))  # default check_same_thread
    orch = Orchestrator(TEMPLATE, audit=sink)
    results = orch.run_many(["Bonjour"] * 8, concurrency=4, return_exceptions=True)
    assert [type(r).__name__ for r in results] == ["Result"] * 8
    sink.close()
    with closing(sqlite3.connect(database)) as conn:
        (count,) = conn.execute("SELECT COUNT(*) FROM petri_decide_audit").fetchone()
        runs = conn.execute("SELECT COUNT(DISTINCT run_id) FROM petri_decide_audit").fetchone()
    memory = MemoryAuditSink()
    Orchestrator(TEMPLATE, audit=memory).run("Bonjour")
    assert runs == (8,) and count == 8 * len(memory.events)


def test_emit_and_close_from_different_threads(tmp_path):
    database = tmp_path / "audit.db"
    sink = DbApiAuditSink(lambda: sqlite3.connect(database))
    errors: list[BaseException] = []

    def worker(i):
        try:
            sink.emit(_event(run_id=f"t{i}"))
        except BaseException as exc:  # noqa: BLE001  # pragma: no cover - test failure
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    sink.close()  # from the main thread: must not raise
    assert errors == []
    sink.emit(_event(run_id="après-close"))  # reopens a connection
    sink.close()
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM petri_decide_audit").fetchone() == (7,)


def test_errors_reach_the_caller_and_the_sink_keeps_working(tmp_path):
    database = tmp_path / "audit.db"
    sink = DbApiAuditSink(lambda: sqlite3.connect(database))
    sink.emit(_event(seq=1))
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        sink.emit(
            AuditEvent(run_id="r", seq=1, ts=0.0, kind="fired", input_hash="h", config_hash="c")
        )
    sink.emit(_event(seq=2))
    sink.close()
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("SELECT seq FROM petri_decide_audit ORDER BY seq").fetchall() == [
            (1,),
            (2,),
        ]


def test_connection_failure_is_reported_then_retried(tmp_path):
    attempts = []

    def flaky():
        attempts.append(1)
        if len(attempts) == 1:
            raise sqlite3.OperationalError("base indisponible")
        return sqlite3.connect(tmp_path / "audit.db")

    sink = DbApiAuditSink(flaky)
    with pytest.raises(sqlite3.OperationalError, match="base indisponible"):
        sink.emit(_event(seq=1))
    sink.emit(_event(seq=1))
    sink.close()
    assert len(attempts) == 2


def test_unusable_connection_is_replaced():
    opened = []

    class Cursor:
        def execute(self, sql, params=None):
            if sql.startswith("INSERT") and len(opened) == 1:
                raise RuntimeError("connexion perdue")

    class Conn:
        def __init__(self):
            opened.append(self)

        def cursor(self):
            return Cursor()

        def commit(self):
            pass

        def rollback(self):
            raise RuntimeError("connexion perdue")

        def close(self):
            pass

    sink = DbApiAuditSink(Conn)
    with pytest.raises(RuntimeError, match="connexion perdue"):
        sink.emit(_event(seq=1))
    sink.emit(_event(seq=1))  # new connection
    sink.close()
    assert len(opened) == 2
