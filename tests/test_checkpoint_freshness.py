"""Checkpoint freshness: an earlier checkpoint of a run is never resumed (ADR 0009).

A checkpoint signed with the audit key proves who wrote it, not that it is the latest
one. These tests put back an earlier, validly signed checkpoint of a run that went
further (or finished) and check that resumption refuses it, and that the audit
verification reports a run that continued after its ``run_finished``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from helpers import TEMPLATE
from petri_decide import (
    CheckpointError,
    FileCheckpointStore,
    JsonlAuditSink,
    MemoryAuditSink,
    MemoryCheckpointStore,
    Orchestrator,
    StaleCheckpointError,
    verify_audit,
)

KEY = "synthetic-test-only-audit-key-5b8e1d0c7a9f4e2d6c3b1a0f9e8d7c6b"
TEXT = "Compare les offres A et B et recommande la meilleure."


def ok_llm(task):
    task.charge(1)
    return "ok"


class RecordingStore(FileCheckpointStore):
    """File store that keeps a copy of every checkpoint written."""

    def __init__(self, directory):
        super().__init__(directory)
        self.history: list[dict[str, Any]] = []

    def save(self, run_id, state):
        self.history.append(json.loads(json.dumps(state)))
        super().save(run_id, state)


class PlainDictStore:
    """Minimal custom store: only the four methods of the CheckpointStore contract."""

    def __init__(self):
        self.states: dict[str, str] = {}
        self.history: list[dict[str, Any]] = []

    def save(self, run_id, state):
        self.history.append(json.loads(json.dumps(state)))
        self.states[run_id] = json.dumps(state)

    def load(self, run_id):
        raw = self.states.get(run_id)
        return None if raw is None else json.loads(raw)

    def delete(self, run_id):
        self.states.pop(run_id, None)

    def list_runs(self):
        return sorted(self.states)


def _orchestrator(store, audit):
    return Orchestrator(
        TEMPLATE,
        executors={"llm": ok_llm},
        checkpoints=store,
        audit=audit,
        audit_key=KEY,
        audit_key_env=None,
    )


def _kinds(tmp_path) -> list[str]:
    lines = (tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line)["kind"] for line in lines]


def _earlier(history: list[dict[str, Any]]) -> dict[str, Any]:
    """First checkpoint written after a step, while the run was not finished."""
    return next(c for c in history if c["path"] and not c["finished"])


def test_an_earlier_signed_checkpoint_of_a_finished_run_is_not_resumed(tmp_path):
    store = RecordingStore(tmp_path / "checkpoints")
    with JsonlAuditSink(tmp_path / "audit.jsonl") as audit:
        result = _orchestrator(store, audit).run(TEXT, run_id="r1")
    assert result.final_state == "deployed"
    # The checkpoint file is put back to an earlier, validly signed version of the run.
    store.save("r1", _earlier(store.history))
    with JsonlAuditSink(tmp_path / "audit.jsonl") as audit:
        with pytest.raises(CheckpointError, match="outdated checkpoint"):
            _orchestrator(store, audit).resume("r1")
    # Nothing was replayed: the audit still verifies, with a single run_finished.
    kinds = _kinds(tmp_path)
    assert kinds.count("run_finished") == 1 and "run_resumed" not in kinds
    assert verify_audit(tmp_path / "audit.jsonl", key=KEY, key_env=None).ok


def test_verify_audit_reports_events_after_run_finished_as_an_error(tmp_path):
    # A custom store without freshness record cannot refuse the earlier checkpoint at
    # resumption. Stricter since the review round: with the run's audit configured, the
    # resumption is refused (tests/test_freshness_audit.py); when the resumption writes to
    # another file (rotation), the verification of the whole audit reports the replay.
    store = PlainDictStore()
    with JsonlAuditSink(tmp_path / "audit.jsonl") as audit:
        _orchestrator(store, audit).run(TEXT, run_id="r1")
        store.save("r1", _earlier(store.history))
        with pytest.raises(StaleCheckpointError, match="according to its audit"):
            _orchestrator(store, audit).resume("r1")
    with JsonlAuditSink(tmp_path / "rotated.jsonl") as audit:
        _orchestrator(store, audit).resume("r1")
    whole = tmp_path / "audit.jsonl"
    with whole.open("a", encoding="utf-8") as stream:
        stream.write((tmp_path / "rotated.jsonl").read_text(encoding="utf-8"))
    kinds = _kinds(tmp_path)
    assert kinds.count("run_finished") == 2
    report = verify_audit(whole, key=KEY, key_env=None)
    assert not report.ok
    assert any("after run_finished" in error for error in report.errors)
    assert "INTACT" not in report.summary()


# -- freshness record: every way of getting around it is refused ----------------------


class Crash(BaseException):
    """Abrupt stop (not an Exception: nothing catches it)."""


def _crash_at_review(task):
    raise Crash


def _crashed_run(store, audit=()):
    """Run stopped at the human review: checkpoints after route_llm and after run_llm."""
    with pytest.raises(Crash):
        Orchestrator(
            TEMPLATE,
            executors={"llm": ok_llm},
            human=_crash_at_review,
            checkpoints=store,
            audit=audit,
            audit_key=KEY,
            audit_key_env=None,
        ).run(TEXT, run_id="r1")


def test_generations_increase_by_one_at_each_save(tmp_path):
    store = RecordingStore(tmp_path)
    _orchestrator(store, ()).run(TEXT, run_id="r1")
    generations = [c["generation"] for c in store.history]
    assert generations == list(range(1, len(generations) + 1))
    record = store.load_freshness("r1")
    assert record["generation"] == generations[-1] and record["finished"] is True
    assert record["format"] == "petri-decide/checkpoint-freshness@1"


@pytest.mark.parametrize("store_kind", ["file", "memory"])
def test_an_earlier_checkpoint_of_an_unfinished_run_is_refused(tmp_path, store_kind):
    if store_kind == "file":
        store = RecordingStore(tmp_path)
    else:
        store = MemoryCheckpointStore()
        store.history = []
        real_save = store.save

        def save(run_id, state):
            store.history.append(json.loads(json.dumps(state)))
            real_save(run_id, state)

        store.save = save
    _crashed_run(store)
    latest = store.load("r1")
    assert latest["path"] == ["route_llm", "run_llm"] and not latest["finished"]
    earlier = next(c for c in store.history if c["path"] == ["route_llm"])
    store.save("r1", earlier)
    with pytest.raises(StaleCheckpointError, match=r"outdated checkpoint \(generation"):
        _orchestrator(store, ()).resume("r1")
    store.save("r1", latest)  # the latest one is accepted
    assert _orchestrator(store, ()).resume("r1").final_state == "deployed"


def test_a_deleted_freshness_record_refuses_the_resumption(tmp_path):
    store = FileCheckpointStore(tmp_path)
    _crashed_run(store)
    (tmp_path / "r1.freshness").unlink()
    with pytest.raises(
        StaleCheckpointError, match="freshness record of this checkpoint is missing"
    ):
        _orchestrator(store, ()).resume("r1")


def test_an_altered_or_foreign_freshness_record_is_refused(tmp_path):
    store = FileCheckpointStore(tmp_path)
    _crashed_run(store)
    path = tmp_path / "r1.freshness"
    original = json.loads(path.read_text())
    lowered = {**original, "generation": 1}  # mac no longer matches
    path.write_text(json.dumps(lowered))
    with pytest.raises(StaleCheckpointError, match="invalid freshness record"):
        _orchestrator(store, ()).resume("r1")
    path.write_text(json.dumps({**original, "run_id": "other"}))
    with pytest.raises(StaleCheckpointError, match="invalid freshness record"):
        _orchestrator(store, ()).resume("r1")
    path.write_text("{")
    with pytest.raises(CheckpointError, match="unreadable freshness record"):
        _orchestrator(store, ()).resume("r1")
    future = {**original, "format": "petri-decide/checkpoint-freshness@2", "format_version": 2}
    path.write_text(json.dumps(future))
    with pytest.raises(CheckpointError, match="newer petri-decide"):
        _orchestrator(store, ()).resume("r1")


def test_a_validly_signed_record_with_invalid_content_is_refused():
    from petri_decide.audit.chain import AuditHasher, resolve_audit_key

    store = MemoryCheckpointStore()
    _crashed_run(store)
    record = store.load_freshness("r1")
    record["generation"] = "7"
    record.pop("mac")
    record["mac"] = AuditHasher(resolve_audit_key(KEY, None)).checkpoint_mac(record)
    store.save_freshness("r1", record)
    with pytest.raises(StaleCheckpointError, match="invalid freshness record content"):
        _orchestrator(store, ()).resume("r1")


def test_a_crash_between_the_checkpoint_and_its_record_still_resumes(tmp_path, monkeypatch):
    store = FileCheckpointStore(tmp_path)
    calls = []
    real = FileCheckpointStore.save_freshness

    def failing(self, run_id, record):
        calls.append(record["generation"])
        if record["generation"] == 3:  # the checkpoint of generation 3 is already written
            raise Crash
        real(self, run_id, record)

    monkeypatch.setattr(FileCheckpointStore, "save_freshness", failing)
    with pytest.raises(Crash):
        _orchestrator(store, ()).run(TEXT, run_id="r1")
    monkeypatch.setattr(FileCheckpointStore, "save_freshness", real)
    assert calls[:2] == [0, 1] and store.load("r1")["generation"] == 3
    assert store.load_freshness("r1")["generation"] == 2
    assert _orchestrator(store, ()).resume("r1").final_state == "deployed"


def test_delete_and_purge_remove_the_freshness_record(tmp_path):
    store = FileCheckpointStore(tmp_path)
    _orchestrator(store, ()).run(TEXT, run_id="r1")
    _orchestrator(store, ()).run(TEXT, run_id="r2")
    assert store.list_runs() == ["r1", "r2"]  # the record is not a run
    store.delete("r1")
    assert store.load_freshness("r1") is None and not (tmp_path / "r1.freshness").exists()
    assert store.purge(0) == ["r2"] and store.load_freshness("r2") is None
    memory = MemoryCheckpointStore()
    _orchestrator(memory, ()).run(TEXT, run_id="m1")
    _orchestrator(memory, ()).run(TEXT, run_id="m2")
    memory.delete("m1")
    assert memory.load_freshness("m1") is None
    assert memory.purge(0) == ["m2"] and memory.load_freshness("m2") is None


def test_an_earlier_checkpoint_of_a_purged_run_is_refused(tmp_path):
    store = RecordingStore(tmp_path)
    _orchestrator(store, ()).run(TEXT, run_id="r1")
    earlier = _earlier(store.history)
    assert store.purge(0) == ["r1"]
    store.save("r1", earlier)  # an old copy put back after the purge
    with pytest.raises(StaleCheckpointError, match="missing"):
        _orchestrator(store, ()).resume("r1")


def test_the_record_is_synced_when_created_and_renamed_afterwards(tmp_path, monkeypatch):
    import os
    import stat
    import sys

    if sys.platform == "win32":  # pragma: no cover
        pytest.skip("folder fsync: POSIX")
    seen = []
    real = os.fsync

    def spy(fd):
        seen.append("dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
        real(fd)

    store = FileCheckpointStore(tmp_path)
    monkeypatch.setattr(os, "fsync", spy)
    store.save_freshness("r1", {"generation": 0})
    assert seen == ["file"]  # created: synced (the next checkpoint save syncs the folder)
    store.save_freshness("r1", {"generation": 1})
    assert seen == ["file"]  # replaced: atomic rename only (a lagging record is safe)
    store.save("r1", {"generation": 1})
    assert seen == ["file", "file", "dir"]
    assert not list(tmp_path.glob(".tmp-*"))


def test_a_failed_record_write_leaves_no_temporary_file(tmp_path, monkeypatch):
    store = FileCheckpointStore(tmp_path)

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("petri_decide.persistence.store._replace", broken)
    with pytest.raises(OSError, match="disk full"):
        store.save_freshness("r1", {"generation": 0})
    assert not list(tmp_path.iterdir())


def test_verify_audit_refuses_a_resumption_from_an_older_generation():
    store = PlainDictStore()  # no freshness record: only the audit can tell
    sink = MemoryAuditSink()
    _crashed_run(store, sink)
    with pytest.raises(Crash):  # first resumption, interrupted again at the review
        Orchestrator(
            TEMPLATE,
            executors={"llm": ok_llm},
            human=_crash_at_review,
            checkpoints=store,
            audit=sink,
            audit_key=KEY,
            audit_key_env=None,
        ).resume("r1")
    store.save("r1", next(c for c in store.history if c["path"] == ["route_llm"]))
    _orchestrator(store, sink).resume("r1")
    generations = [e.extra["checkpoint_generation"] for e in sink.events if e.kind == "run_resumed"]
    assert len(generations) == 2 and generations[1] < generations[0]
    report = verify_audit(sink.events, key=KEY, key_env=None)
    assert not report.ok
    assert any("not newer than generation" in e for e in report.errors)


def test_verify_audit_reports_an_invalid_checkpoint_generation():
    from petri_decide.audit.chain import AuditHasher, resolve_audit_key

    store = MemoryCheckpointStore()
    sink = MemoryAuditSink()
    _crashed_run(store, sink)
    _orchestrator(store, sink).resume("r1")
    events = [e.to_dict() for e in sink.events]
    resumed = next(e for e in events if e["kind"] == "run_resumed")
    resumed["extra"]["checkpoint_generation"] = -1
    hasher, previous = AuditHasher(resolve_audit_key(KEY, None)), None
    for event in events:  # re-sign the chain: only the generation is wrong
        event["prev_hash"] = previous if event["kind"] != "run_resumed" else event["prev_hash"]
        event["hash"] = hasher.event_hash(event)
        previous = event["hash"]
    report = verify_audit(events, key=KEY, key_env=None)
    assert any("invalid checkpoint_generation -1" in e for e in report.errors)


def test_a_freshness_record_deleted_while_being_read_is_absent(tmp_path, monkeypatch):
    store = FileCheckpointStore(tmp_path)
    # The record disappears between the existence test and the read (concurrent delete).
    monkeypatch.setattr(type(tmp_path), "exists", lambda self: True)
    assert store.load_freshness("r1") is None
    assert store.load("r1") is None
