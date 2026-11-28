"""Phase 3, item 7: durable writes (fsync) of the JSONL audit and the checkpoints.

In 0.3.0, ``JsonlAuditSink`` claimed to "force the write to disk" but only did a
``flush``; ``FileCheckpointStore`` did not sync the folder after ``os.replace`` (the
rename could be lost in a power cut).
"""

from __future__ import annotations

import os
import stat
import sys

import pytest

from petri_decide import FileCheckpointStore
from petri_decide.audit import AuditEvent, JsonlAuditSink


@pytest.fixture
def fsyncs(monkeypatch):
    calls: list[str] = []
    real = os.fsync

    def spy(fd):
        calls.append("dossier" if stat.S_ISDIR(os.fstat(fd).st_mode) else "fichier")
        return real(fd)

    monkeypatch.setattr(os, "fsync", spy)
    return calls


def _event(seq: int) -> AuditEvent:
    return AuditEvent(
        run_id="r", seq=seq, ts=0.0, kind="run_started", input_hash="h", config_hash="c"
    )


# Windows cannot sync a folder (fsync_directory has no effect there, documented).
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="folder fsync: POSIX")


@posix_only
def test_jsonl_sink_is_durable_by_default(tmp_path, fsyncs):
    sink = JsonlAuditSink(tmp_path / "audit.jsonl")
    sink.emit(_event(1))
    assert fsyncs == ["fichier", "dossier"]  # creation: the folder too
    sink.emit(_event(2))
    assert fsyncs == ["fichier", "dossier", "fichier"]
    assert len((tmp_path / "audit.jsonl").read_text().splitlines()) == 2
    sink.close()


def test_jsonl_sink_fsync_can_be_disabled(tmp_path, fsyncs):
    sink = JsonlAuditSink(tmp_path / "audit.jsonl", fsync=False)
    sink.emit(_event(1))
    assert fsyncs == []
    assert (tmp_path / "audit.jsonl").read_text().count("\n") == 1
    sink.close()


@posix_only
def test_checkpoint_save_syncs_the_directory_after_replace(tmp_path, fsyncs):
    store = FileCheckpointStore(tmp_path)
    store.save("r1", {"a": 1})
    assert fsyncs == ["fichier", "dossier"]
    assert store.load("r1") == {"a": 1}
