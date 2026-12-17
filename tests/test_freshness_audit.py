"""Checkpoint freshness cross-checked with the audit (ADR 0009, review findings).

The freshness record of the store does not cover three cases: a run written by 0.8.1
(no record yet), a checkpoint and its record restored together, and a migration that
would rewrite an earlier copy in the current format. When a JSON Lines audit of the run
is configured, resumption and migration read it: a run already finished there, or a
checkpoint behind it, is refused. Synthetic keys and texts only.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from helpers import TEMPLATE
from petri_decide import (
    AuditUnreadableError,
    CheckpointError,
    DbApiAuditSink,
    FileCheckpointStore,
    FileRunCoordinator,
    JsonlAuditSink,
    Orchestrator,
    StaleCheckpointError,
    verify_audit,
)
from petri_decide.audit import history
from petri_decide.audit.chain import AuditHasher

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "compat_081"
# Synthetic key of the fixtures (generate.py), never a real secret.
KEY = "synthetic-test-only-audit-key-0f7c2a9d4e6b8a1c3d5e7f9a0b2c4d6e"
TEXT = "Compare les offres A et B et recommande la meilleure."


def ok_llm(task):
    return "ok"


def approve(task):
    return True


@pytest.fixture
def compat(tmp_path):
    """Copy of the 0.8.1 fixtures (checkpoints, receipts, audit and head)."""
    target = tmp_path / "compat"
    shutil.copytree(FIXTURES, target, ignore=shutil.ignore_patterns("*.py", "__pycache__"))
    return target


def _orchestrator(store, audit=(), **options):
    return Orchestrator(
        TEMPLATE,
        executors={"llm": ok_llm},
        checkpoints=store,
        audit=audit,
        audit_key=KEY,
        audit_key_env=None,
        **options,
    )


def _put_back_earlier(compat: Path) -> FileCheckpointStore:
    store = FileCheckpointStore(compat / "checkpoints")
    earlier = json.loads((compat / "compat-finished.earlier.json").read_text(encoding="utf-8"))
    store.save("compat-finished", earlier)
    return store


def _kinds(path: Path, run_id: str) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [e["kind"] for e in map(json.loads, lines) if e["run_id"] == run_id]


class RecordingStore(FileCheckpointStore):
    """File store keeping a copy of every checkpoint and freshness record written."""

    def __init__(self, directory):
        super().__init__(directory)
        self.history: list[tuple[dict[str, Any], dict[str, Any] | None]] = []

    def save(self, run_id, state):
        super().save(run_id, state)
        self.history.append((json.loads(json.dumps(state)), None))

    def save_freshness(self, run_id, record):
        super().save_freshness(run_id, record)
        if self.history:
            state, _ = self.history[-1]
            self.history[-1] = (state, json.loads(json.dumps(record)))


# -- runs written by 0.8.1 ------------------------------------------------------------


def test_resuming_a_finished_0_8_1_run_protects_it_from_an_earlier_copy(compat):
    store = FileCheckpointStore(compat / "checkpoints")
    result = _orchestrator(store).resume("compat-finished")  # finished: nothing to play
    assert result.final_state == "deployed"
    assert store.load_freshness("compat-finished") is not None
    _put_back_earlier(compat)
    with pytest.raises(StaleCheckpointError, match="outdated checkpoint"):
        _orchestrator(store).resume("compat-finished")


def test_an_earlier_0_8_1_checkpoint_is_refused_when_its_audit_shows_the_run_finished(compat):
    store = _put_back_earlier(compat)
    with JsonlAuditSink(compat / "audit.jsonl") as audit:
        with pytest.raises(StaleCheckpointError, match="already finished according to its audit"):
            _orchestrator(store, audit).resume("compat-finished")
    assert _kinds(compat / "audit.jsonl", "compat-finished").count("run_finished") == 1
    assert "run_resumed" not in _kinds(compat / "audit.jsonl", "compat-finished")
    report = verify_audit(compat / "audit.jsonl", key=KEY, key_env=None, allow_incomplete=True)
    assert report.ok, report.errors


def test_an_interrupted_0_8_1_run_still_resumes_with_its_audit(compat):
    store = FileCheckpointStore(compat / "checkpoints")
    with JsonlAuditSink(compat / "audit.jsonl") as audit:
        result = _orchestrator(store, audit).resume("compat-interrupted")
    assert result.ok
    report = verify_audit(compat / "audit.jsonl", key=KEY, key_env=None)
    assert report.ok, report.errors


def test_production_strict_refuses_an_unmigrated_0_8_1_checkpoint(compat):
    store = FileCheckpointStore(compat / "checkpoints")
    with JsonlAuditSink(compat / "audit.jsonl") as audit:
        strict = _orchestrator(
            store,
            audit,
            human=approve,
            profile="production-strict",
            coordinator=FileRunCoordinator(compat / "leases"),
        )
        with pytest.raises(CheckpointError, match="migrate-checkpoints"):
            strict.resume("compat-interrupted")
        assert store.load("compat-interrupted")["format"] == "petri-decide/checkpoint@2"
        # Migration stays possible from a strict orchestrator, then resumption works.
        assert strict.migrate_checkpoints(["compat-interrupted"]) == ["compat-interrupted"]
        assert strict.resume("compat-interrupted").ok


# -- B2: migration of an earlier copy ---------------------------------------------------


def test_migration_refuses_an_earlier_copy_of_a_run_finished_in_the_audit(compat):
    store = _put_back_earlier(compat)
    with JsonlAuditSink(compat / "audit.jsonl") as audit:
        orch = _orchestrator(store, audit)
        with pytest.raises(
            StaleCheckpointError, match="1 checkpoint\\(s\\) refused.*compat-finished"
        ):
            orch.migrate_checkpoints()
    assert store.load("compat-finished")["format"] == "petri-decide/checkpoint@2"
    # The other run was migrated all the same.
    assert store.load("compat-interrupted")["format"] == "petri-decide/checkpoint@3"


def test_migration_of_a_0_8_1_checkpoint_needs_an_audit_or_an_explicit_opt_out(compat):
    store = FileCheckpointStore(compat / "checkpoints")
    with pytest.raises(CheckpointError, match="allow_unchecked"):
        _orchestrator(store).migrate_checkpoints(["compat-interrupted"])
    assert store.load("compat-interrupted")["format"] == "petri-decide/checkpoint@2"
    with pytest.warns(UserWarning, match="not checked against an audit"):
        migrated = _orchestrator(store).migrate_checkpoints(
            ["compat-interrupted"], allow_unchecked=True
        )
    assert migrated == ["compat-interrupted"]


# -- I1: joint rollback of the checkpoint and its record -----------------------------


def test_a_checkpoint_restored_with_its_record_is_refused_by_the_audit(tmp_path):
    store = RecordingStore(tmp_path / "checkpoints")
    with JsonlAuditSink(tmp_path / "audit.jsonl") as audit:
        result = _orchestrator(store, audit).run(TEXT, run_id="r1")
    assert result.final_state == "deployed"
    state, record = next((s, r) for s, r in store.history if s["path"] and not s["finished"])
    assert record is not None and record["generation"] == state["generation"]
    store.save("r1", state)  # both restored together: the store alone cannot see it
    store.save_freshness("r1", record)
    with JsonlAuditSink(tmp_path / "audit.jsonl") as audit:
        with pytest.raises(StaleCheckpointError, match="according to its audit"):
            _orchestrator(store, audit).resume("r1")
    assert _kinds(tmp_path / "audit.jsonl", "r1").count("run_finished") == 1


def test_a_resumption_whose_generation_does_not_advance_is_refused(tmp_path):
    store = RecordingStore(tmp_path / "checkpoints")
    with JsonlAuditSink(tmp_path / "audit.jsonl") as audit:
        orch = _orchestrator(store, audit)
        orch.run(TEXT, run_id="r1")
    state, record = next((s, r) for s, r in store.history if s["path"] and not s["finished"])
    # Synthetic audit of another file: the run was already resumed from a later generation,
    # with sequence numbers this checkpoint covers.
    synthetic = tmp_path / "synthetic.jsonl"
    event = {"run_id": "r1", "seq": 1, "kind": "run_resumed"}
    event["extra"] = {"checkpoint_generation": state["generation"] + 1}
    synthetic.write_text(json.dumps(event) + "\n", encoding="utf-8")
    store.save("r1", state)
    store.save_freshness("r1", record)
    with JsonlAuditSink(synthetic) as audit:
        with pytest.raises(StaleCheckpointError, match="does not advance"):
            _orchestrator(store, audit).resume("r1")


def test_a_torn_last_line_of_the_audit_does_not_prevent_resumption(compat):
    with (compat / "audit.jsonl").open("a", encoding="utf-8") as stream:
        stream.write('{"run_id": "compat-interrupted", "seq": 9')  # crash while writing
    store = FileCheckpointStore(compat / "checkpoints")
    with JsonlAuditSink(compat / "audit.jsonl") as audit:
        assert _orchestrator(store, audit).resume("compat-interrupted").ok


# -- M5: a checkpoint resumed under another run_id ---------------------------------------


def test_a_checkpoint_copied_under_another_run_id_is_refused(tmp_path):
    store = FileCheckpointStore(tmp_path / "checkpoints")
    with JsonlAuditSink(tmp_path / "audit.jsonl") as audit:
        _orchestrator(store, audit).run(TEXT, run_id="r1")
    shutil.copy(tmp_path / "checkpoints" / "r1.json", tmp_path / "checkpoints" / "r2.json")
    with pytest.raises(CheckpointError, match="belongs to run 'r1', not 'r2'"):
        _orchestrator(store).resume("r2")


# -- crash between run_finished and the final checkpoint --------------------------------


class CrashBeforeFinalCheckpoint(RecordingStore):
    """Store failing to write the final checkpoint: a crash right after run_finished."""

    def save(self, run_id, state):
        if state.get("finished"):
            raise OSError("synthetic crash before the final checkpoint")
        super().save(run_id, state)


def _crash_after_run_finished(tmp_path, audit=None):
    crashing = CrashBeforeFinalCheckpoint(tmp_path / "checkpoints")
    sink = audit if audit is not None else JsonlAuditSink(tmp_path / "audit.jsonl")
    with sink:
        with pytest.raises(OSError, match="synthetic crash"):
            _orchestrator(crashing, sink).run(TEXT, run_id="r1")
    return crashing


def test_a_crash_between_run_finished_and_the_final_checkpoint_is_completed_at_resumption(
    tmp_path,
):
    _crash_after_run_finished(tmp_path)
    audit_path = tmp_path / "audit.jsonl"
    assert _kinds(audit_path, "r1")[-1] == "run_finished"
    before = audit_path.read_bytes()
    store = FileCheckpointStore(tmp_path / "checkpoints")
    assert store.load("r1")["finished"] is False
    with JsonlAuditSink(audit_path) as audit:
        result = _orchestrator(store, audit).resume("r1")
        again = _orchestrator(store, audit).resume("r1")
    assert result.ok and result.final_state == again.final_state == "deployed"
    assert audit_path.read_bytes() == before  # nothing executed, nothing emitted
    assert store.load("r1")["finished"] is True
    assert store.load_freshness("r1")["finished"] is True
    report = verify_audit(audit_path, key=KEY, key_env=None)
    assert report.ok, report.errors


def test_completion_from_the_audit_needs_the_checkpoint_written_just_before_run_finished(
    tmp_path,
):
    crashing = _crash_after_run_finished(tmp_path)
    (state, record), _latest = crashing.history[-2], crashing.history[-1]
    assert record is not None and not state["finished"]
    store = FileCheckpointStore(tmp_path / "checkpoints")
    store.save("r1", state)  # one step earlier, restored with its record
    store.save_freshness("r1", record)
    with JsonlAuditSink(tmp_path / "audit.jsonl") as audit:
        with pytest.raises(StaleCheckpointError, match="already finished according to its audit"):
            _orchestrator(store, audit).resume("r1")
    assert store.load("r1")["finished"] is False


# -- audit kept in a database -------------------------------------------------------------


def _db_sink(tmp_path):
    return DbApiAuditSink(lambda: sqlite3.connect(tmp_path / "audit.db"))


def test_a_db_api_audit_sink_answers_the_run_history(tmp_path):
    sink = _db_sink(tmp_path)
    with sink:
        assert sink.run_history("r1") is None
        _orchestrator(FileCheckpointStore(tmp_path / "checkpoints"), sink).run(TEXT, run_id="r1")
        found = sink.run_history("r1")
    assert found is not None and found.finished and found.last_seq > 1
    assert found.finish is not None and found.finish.final_state == "deployed"


def test_a_checkpoint_restored_with_its_record_is_refused_by_a_db_api_audit(tmp_path):
    store = RecordingStore(tmp_path / "checkpoints")
    with _db_sink(tmp_path) as sink:
        _orchestrator(store, sink).run(TEXT, run_id="r1")
    state, record = next((s, r) for s, r in store.history if s["path"] and not s["finished"])
    store.save("r1", state)
    store.save_freshness("r1", record)
    with _db_sink(tmp_path) as sink:
        with pytest.raises(StaleCheckpointError, match="according to its audit"):
            _orchestrator(store, sink).resume("r1")


def test_a_crash_after_run_finished_is_completed_with_a_db_api_audit(tmp_path):
    _crash_after_run_finished(tmp_path, _db_sink(tmp_path))
    store = FileCheckpointStore(tmp_path / "checkpoints")
    with _db_sink(tmp_path) as sink:
        assert _orchestrator(store, sink).resume("r1").final_state == "deployed"
    assert store.load("r1")["finished"] is True
    with closing(sqlite3.connect(tmp_path / "audit.db")) as conn, conn:
        kinds = [k for (k,) in conn.execute("SELECT kind FROM petri_decide_audit ORDER BY seq")]
    assert kinds.count("run_finished") == 1 and "run_resumed" not in kinds


# -- unreadable audit ---------------------------------------------------------------------


def _refusing_open(path, real_open):
    def refusing(self, *args, **kwargs):
        if self == path:
            raise PermissionError(13, "Permission denied", str(self))
        return real_open(self, *args, **kwargs)

    return refusing


def test_an_unreadable_audit_refuses_resumption_naming_only_its_path(compat, monkeypatch):
    path = compat / "audit.jsonl"
    store = FileCheckpointStore(compat / "checkpoints")
    with JsonlAuditSink(path) as audit:
        orch = _orchestrator(store, audit)
        monkeypatch.setattr(Path, "open", _refusing_open(path, Path.open))
        with pytest.raises(AuditUnreadableError, match="cannot be read") as caught:
            orch.resume("compat-interrupted")
        monkeypatch.undo()
    assert isinstance(caught.value, CheckpointError)
    assert str(path) in str(caught.value) and "PermissionError" in str(caught.value)
    assert store.load("compat-interrupted")["format"] == "petri-decide/checkpoint@2"


def _append_bytes(path, data: bytes):
    with path.open("ab") as stream:
        stream.write(data)


def test_an_audit_line_that_is_not_utf_8_refuses_resumption_without_quoting_it(compat):
    path = compat / "audit.jsonl"
    canary = b"CANARY-synthetic-0d1f"
    _append_bytes(
        path,
        b'{"kind": "run_finished", "note": "' + canary + b'\xff\xfe", '
        b'"run_id": "compat-interrupted"}\n',
    )
    store = FileCheckpointStore(compat / "checkpoints")
    with JsonlAuditSink(path) as audit:
        with pytest.raises(AuditUnreadableError, match="UTF-8") as caught:
            _orchestrator(store, audit).resume("compat-interrupted")
    assert str(path) in str(caught.value)
    assert "CANARY" not in str(caught.value)


def test_an_unreadable_audit_refuses_migration(compat):
    path = compat / "audit.jsonl"
    _append_bytes(path, b'{"run_id": "compat-interrupted", "x": "\xff"}\n')
    store = FileCheckpointStore(compat / "checkpoints")
    with JsonlAuditSink(path) as audit:
        with pytest.raises(AuditUnreadableError, match="not valid UTF-8"):
            _orchestrator(store, audit).migrate_checkpoints(["compat-interrupted"])
    assert store.load("compat-interrupted")["format"] == "petri-decide/checkpoint@2"


# -- oversized audit lines ------------------------------------------------------------------


def test_the_audit_line_cap_is_a_documented_constant():
    assert history.MAX_AUDIT_LINE_BYTES == 4 * 1024 * 1024
    docs = (Path(__file__).resolve().parents[1] / "docs" / "persistence.md").read_text("utf-8")
    assert "MAX_AUDIT_LINE_BYTES" in docs


@pytest.mark.parametrize("pad_first", [False, True])
def test_an_oversized_audit_line_about_the_run_refuses_resumption(compat, monkeypatch, pad_first):
    monkeypatch.setattr(history, "MAX_AUDIT_LINE_BYTES", 4096)
    event = {"kind": "run_finished", "run_id": "compat-interrupted"}
    padded = {"a_pad": "x" * 10_000, **event} if pad_first else {**event, "z_pad": "x" * 10_000}
    _append_bytes(compat / "audit.jsonl", (json.dumps(padded) + "\n").encode())
    store = FileCheckpointStore(compat / "checkpoints")
    with JsonlAuditSink(compat / "audit.jsonl") as audit:
        with pytest.raises(AuditUnreadableError, match="exceeds"):
            _orchestrator(store, audit).resume("compat-interrupted")


def test_an_oversized_audit_line_about_another_run_is_skipped(compat, monkeypatch):
    monkeypatch.setattr(history, "MAX_AUDIT_LINE_BYTES", 4096)
    other = {"a_pad": "x" * 10_000, "kind": "run_finished", "run_id": "another-run"}
    _append_bytes(compat / "audit.jsonl", (json.dumps(other) + "\n").encode())
    store = FileCheckpointStore(compat / "checkpoints")
    with JsonlAuditSink(compat / "audit.jsonl") as audit:
        assert _orchestrator(store, audit).resume("compat-interrupted").ok


def test_a_checkpoint_behind_its_audit_is_refused(tmp_path):
    store = RecordingStore(tmp_path / "checkpoints")
    with JsonlAuditSink(tmp_path / "audit.jsonl") as audit:
        _orchestrator(store, audit).run(TEXT, run_id="r1")
    state, record = next((s, r) for s, r in store.history if s["path"] and not s["finished"])
    synthetic = tmp_path / "synthetic.jsonl"  # events beyond the checkpoint, run not finished
    event = {"run_id": "r1", "seq": state["seq_reserved"] + 1, "kind": "decision"}
    synthetic.write_text(json.dumps(event) + "\n", encoding="utf-8")
    store.save("r1", state)
    store.save_freshness("r1", record)
    with JsonlAuditSink(synthetic) as audit:
        with pytest.raises(StaleCheckpointError, match="checkpoint behind its audit"):
            _orchestrator(store, audit).resume("r1")


def test_completion_is_refused_when_the_audit_shows_a_later_resumption(tmp_path):
    crashing = _crash_after_run_finished(tmp_path)
    state, _ = crashing.history[-1]
    synthetic = tmp_path / "synthetic.jsonl"
    event = {"run_id": "r1", "seq": 1, "kind": "run_resumed"}
    event["extra"] = {"checkpoint_generation": state["generation"]}
    synthetic.write_text(json.dumps(event) + "\n", encoding="utf-8")
    store = FileCheckpointStore(tmp_path / "checkpoints")
    with JsonlAuditSink(tmp_path / "audit.jsonl") as audit, JsonlAuditSink(synthetic) as other:
        with pytest.raises(StaleCheckpointError, match="already finished according to its audit"):
            _orchestrator(store, [audit, other]).resume("r1")


# -- second review of 59cb837: forged run_finished, DB line cap in bytes -------------------


def _forge_run_finished(audit_path: Path, run_id: str, forged_hash: str) -> None:
    """Replace the run's real run_finished by a hand-written copy with a forged hash."""
    lines = audit_path.read_text(encoding="utf-8").splitlines()
    events = [json.loads(line) for line in lines]
    last = max(i for i, e in enumerate(events) if e["run_id"] == run_id)
    real = events.pop(last)
    assert real["kind"] == "run_finished"
    forged = {**real, "hash": forged_hash, "mac": "0" * 64}
    kept = [json.dumps(e, sort_keys=True) for e in events]
    audit_path.write_text("\n".join([*kept, json.dumps(forged, sort_keys=True)]) + "\n", "utf-8")


@pytest.mark.parametrize("forgery", ["zeros", "plain"])
def test_an_unsigned_run_finished_appended_by_hand_does_not_complete_the_run(tmp_path, forgery):
    _crash_after_run_finished(tmp_path)
    audit_path = tmp_path / "audit.jsonl"
    events = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
    real = next(e for e in reversed(events) if e["kind"] == "run_finished")
    # "plain": recomputed without the key, as anyone could.
    forged_hash = "0" * 64 if forgery == "zeros" else AuditHasher(None).event_hash(real)
    _forge_run_finished(audit_path, "r1", forged_hash)
    before = audit_path.read_bytes()
    store = FileCheckpointStore(tmp_path / "checkpoints")
    assert store.load("r1")["finished"] is False
    with JsonlAuditSink(audit_path) as audit:
        with pytest.raises(CheckpointError, match="does not verify with the audit key"):
            _orchestrator(store, audit).resume("r1")
    assert store.load("r1")["finished"] is False  # not completed from a forged event
    assert audit_path.read_bytes() == before


def test_the_db_api_line_cap_counts_bytes_not_characters(tmp_path, monkeypatch):
    sink = _db_sink(tmp_path)
    store = FileCheckpointStore(tmp_path / "checkpoints")
    with sink:
        _orchestrator(store, sink).run(TEXT, run_id="r1")
    monkeypatch.setattr(history, "MAX_AUDIT_LINE_BYTES", 4096)
    payload = json.dumps(
        {"run_id": "r1", "seq": 999, "kind": "note", "pad": "é" * 3000}, ensure_ascii=False
    )
    assert len(payload) < 4096 < len(payload.encode("utf-8"))  # short in characters only
    with closing(sqlite3.connect(tmp_path / "audit.db")) as conn, conn:
        conn.execute(
            "INSERT INTO petri_decide_audit (run_id, seq, ts, kind, payload) VALUES (?, ?, ?, ?, ?)",
            ("r1", 999, 0.0, "note", payload),
        )
    conn.close()
    with _db_sink(tmp_path) as audit, pytest.raises(AuditUnreadableError, match="too long"):
        audit.run_history("r1")


def test_a_run_finished_not_matching_its_hash_without_a_key_says_no_key_is_configured(tmp_path):
    def orchestrator(store, audit):
        return Orchestrator(
            TEMPLATE,
            executors={"llm": ok_llm},
            checkpoints=store,
            audit=audit,
            audit_key=None,
            audit_key_env=None,
        )

    audit_path = tmp_path / "audit.jsonl"
    with JsonlAuditSink(audit_path) as sink:
        with pytest.raises(OSError, match="synthetic crash"):
            orchestrator(CrashBeforeFinalCheckpoint(tmp_path / "checkpoints"), sink).run(
                TEXT, run_id="r1"
            )
    _forge_run_finished(audit_path, "r1", "0" * 64)
    store = FileCheckpointStore(tmp_path / "checkpoints")
    with JsonlAuditSink(audit_path) as audit:
        with pytest.raises(CheckpointError, match="no audit key is configured") as caught:
            orchestrator(store, audit).resume("r1")
    assert "with the audit key" not in str(caught.value)
    assert store.load("r1")["finished"] is False
