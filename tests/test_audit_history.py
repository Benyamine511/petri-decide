"""History lookup of the audit (ADR 0009): bounded reads, unreadable files, databases.

Synthetic events only; no real data.
"""

from __future__ import annotations

import io
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from petri_decide import AuditUnreadableError, DbApiAuditSink
from petri_decide.audit import history
from petri_decide.audit.history import RunHistory, merge_histories, run_history


def _write(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path


def _event(**fields) -> bytes:
    return (json.dumps({"run_id": "r1", **fields}) + "\n").encode()


def test_missing_files_give_no_history(tmp_path):
    assert run_history([tmp_path / "absent.jsonl"], "r1") is None


def test_the_last_run_finished_event_is_summarized(tmp_path):
    path = _write(
        tmp_path / "a.jsonl",
        _event(seq=1, kind="run_started")
        + _event(seq=2, kind="run_finished", hash="h2", prev_hash="h1", final_state="done", calls=3)
        + _event(seq=3, kind="run_finished", hash=7, calls=True),
    )
    found = run_history([path], "r1")
    assert found is not None and found.finished_count == 2 and found.last_seq == 3
    assert found.finish is not None and found.finish.seq == 3
    assert found.finish.hash is None and found.finish.calls is None


def test_an_oversized_last_line_without_end_of_line_is_refused_when_it_names_the_run(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(history, "MAX_AUDIT_LINE_BYTES", 64)
    path = _write(tmp_path / "a.jsonl", b'{"pad": "' + b"x" * 500 + b'", "run_id": "r1"')
    with pytest.raises(AuditUnreadableError, match="line 1 .* exceeds 64 bytes"):
        run_history([path], "r1")


def test_a_torn_last_line_that_is_not_utf_8_is_skipped(tmp_path):
    path = _write(
        tmp_path / "a.jsonl", _event(seq=1, kind="run_started") + b'{"run_id": "r1", "x": "\xc3'
    )
    found = run_history([path], "r1")
    assert found is not None and found.last_seq == 1


def test_an_audit_path_that_is_a_directory_is_unreadable(tmp_path):
    with pytest.raises(AuditUnreadableError, match="IsADirectoryError"):
        run_history([tmp_path], "r1")


class _FailingStream(io.BytesIO):
    def readline(self, size=-1):
        raise OSError(5, "Input/output error")


def test_a_read_error_in_the_middle_of_the_file_is_unreadable(tmp_path, monkeypatch):
    path = _write(tmp_path / "a.jsonl", _event(seq=1))
    monkeypatch.setattr(Path, "open", lambda self, *a, **k: _FailingStream())
    with pytest.raises(AuditUnreadableError, match="cannot be read \\(OSError\\)") as caught:
        run_history([path], "r1")
    assert str(path) in str(caught.value) and "Input/output" not in str(caught.value)


def test_histories_of_several_destinations_are_merged():
    assert merge_histories([None, None]) is None
    a = RunHistory(finished=False, last_seq=4, resumed_generation=2)
    b = RunHistory(finished=True, last_seq=6, finished_count=1)
    merged = merge_histories([a, None, b])
    assert merged == RunHistory(
        finished=True, last_seq=6, resumed_generation=2, finished_count=1, finish=None
    )


# -- database ---------------------------------------------------------------------------


def _insert(db: Path, payload: str) -> None:
    sink = DbApiAuditSink(lambda: sqlite3.connect(db))
    with sink:
        assert sink.run_history("r1") is None  # creates the table
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO petri_decide_audit VALUES (?, ?, ?, ?, ?)", ("r1", 1, 0.0, "x", payload)
        )


def test_a_database_payload_that_is_not_json_is_unreadable(tmp_path):
    canary = "CANARY-synthetic-db-7a"
    _insert(tmp_path / "a.db", canary + " {")
    with DbApiAuditSink(lambda: sqlite3.connect(tmp_path / "a.db")) as sink:
        with pytest.raises(AuditUnreadableError, match="petri_decide_audit .*not JSON") as caught:
            sink.run_history("r1")
    assert canary not in str(caught.value)


def test_an_oversized_database_payload_is_unreadable(tmp_path, monkeypatch):
    _insert(tmp_path / "a.db", json.dumps({"run_id": "r1", "pad": "x" * 200}))
    monkeypatch.setattr(history, "MAX_AUDIT_LINE_BYTES", 64)
    with DbApiAuditSink(lambda: sqlite3.connect(tmp_path / "a.db")) as sink:
        with pytest.raises(AuditUnreadableError, match="too long"):
            sink.run_history("r1")


def test_a_database_error_is_unreadable_and_names_the_table_only(tmp_path):
    def connect():
        raise sqlite3.OperationalError("unable to open synthetic-secret-path")

    with DbApiAuditSink(connect, table="audit_t") as sink:
        with pytest.raises(AuditUnreadableError, match="audit_t cannot be read") as caught:
            sink.run_history("r1")
    assert "synthetic-secret-path" not in str(caught.value)
