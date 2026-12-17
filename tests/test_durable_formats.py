"""Versioned durable formats (ADR 0005): envelope, future versions, 0.8.1 compatibility.

The 0.8.1 fixtures of ``tests/fixtures/compat_081`` were written by petri-decide 0.8.1
itself (``generate.py``, synthetic key and text): an interrupted run, a finished run
with an idempotency receipt, the JSON Lines audit and its head. They are copied to a
temporary folder before use, never modified in place.
"""

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path

import pytest

from helpers import TEMPLATE
from petri_decide import (
    CheckpointError,
    FileCheckpointStore,
    FileReceiptStore,
    Idempotent,
    JsonlAuditSink,
    MemoryAuditSink,
    MemoryCheckpointStore,
    Orchestrator,
    ReceiptError,
    StaleCheckpointError,
    verify_audit,
)
from petri_decide.cli import main
from petri_decide.persistence.formats import (
    FORMATS,
    FormatSpec,
    check_format,
    format_name,
    parse_format,
    writer,
)
from petri_decide.routing.adjust import LabelBias
from petri_decide.routing.conformal import ConformalCalibration

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "compat_081"
# Synthetic key of the fixtures (generate.py), never a real secret.
KEY = "synthetic-test-only-audit-key-0f7c2a9d4e6b8a1c3d5e7f9a0b2c4d6e"
TEXT = "Compare les offres A et B et recommande la meilleure."


def ok_llm(task):
    return "ok"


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


# -- the format helpers ---------------------------------------------------------------


def test_every_format_has_a_current_and_readable_versions():
    for kind, spec in FORMATS.items():
        assert spec.kind == kind and spec.current in spec.readable
        assert spec.name == format_name(kind) == f"petri-decide/{kind}@{spec.current}"
        assert parse_format(spec.name) == (kind, spec.current)
    # N-1 (0.8.1) and N-2 (0.5.0) checkpoints stay readable.
    assert FORMATS["checkpoint"].readable == (1, 2, 3)
    assert writer().startswith("petri-decide ")


@pytest.mark.parametrize(
    "value", [None, 3, "", "checkpoint@2", "petri-decide/checkpoint", "petri-decide/x@0"]
)
def test_parse_format_rejects_what_is_not_a_format_name(value):
    assert parse_format(value) is None


def test_check_format_messages():
    assert check_format({"format": "petri-decide/checkpoint@2"}, "checkpoint") == 2
    assert (
        check_format({"format": "petri-decide/checkpoint@3", "format_version": 3}, "checkpoint")
        == 3
    )
    with pytest.raises(ValueError, match="unknown checkpoint format"):
        check_format({"format": "petri-decide/receipt@1"}, "checkpoint")
    with pytest.raises(ValueError, match="unknown checkpoint format"):
        check_format(["not", "a", "mapping"], "checkpoint")
    with pytest.raises(ReceiptError, match="custom message"):
        check_format({}, "receipt", error=ReceiptError, unknown="custom message")
    future = {
        "format": "petri-decide/checkpoint@4",
        "format_version": 4,
        "writer": "petri-decide 9.0.0",
    }
    with pytest.raises(ValueError, match=r"newer petri-decide \(petri-decide 9\.0\.0\).*up to @3"):
        check_format(future, "checkpoint")
    with pytest.raises(ValueError, match="inconsistent checkpoint format"):
        check_format({"format": "petri-decide/checkpoint@3", "format_version": 2}, "checkpoint")
    with pytest.raises(ValueError, match="inconsistent checkpoint format"):
        check_format({"format": "petri-decide/checkpoint@3"}, "checkpoint")
    with pytest.raises(ValueError, match="inconsistent checkpoint format"):
        check_format({"format": "petri-decide/checkpoint@3", "format_version": True}, "checkpoint")


def test_a_version_older_than_the_readable_ones_is_refused(monkeypatch):
    monkeypatch.setitem(FORMATS, "demo", FormatSpec("demo", 3, (2, 3), "demo format"))
    assert check_format({"format": "petri-decide/demo@2", "format_version": 2}, "demo") == 2
    with pytest.raises(ValueError, match=r"no longer readable.*oldest readable: @2"):
        check_format({"format": "petri-decide/demo@1", "format_version": 1}, "demo")


# -- what is written ------------------------------------------------------------------


def test_new_objects_carry_format_version_and_writer(tmp_path):
    store = FileCheckpointStore(tmp_path / "checkpoints")
    receipts = FileReceiptStore(tmp_path / "receipts")
    with JsonlAuditSink(tmp_path / "audit.jsonl") as audit:
        Orchestrator(
            TEMPLATE,
            executors={"llm": Idempotent(ok_llm, receipts)},
            checkpoints=store,
            audit=audit,
            audit_key=KEY,
            audit_key_env=None,
        ).run(TEXT, run_id="r1")
    saved = store.load("r1")
    assert saved["format"] == "petri-decide/checkpoint@3"
    assert saved["format_version"] == 3 and saved["writer"] == writer()
    assert saved["generation"] >= 3 and "migrated_from" not in saved
    receipt = json.loads(next((tmp_path / "receipts").glob("*.json")).read_text())
    assert receipt["format"] == "petri-decide/receipt@1"
    assert receipt["format_version"] == 1 and receipt["writer"] == writer()
    head = json.loads((tmp_path / "audit.jsonl.head").read_text())
    assert head["format_version"] == 1 and head["writer"] == writer()
    started = json.loads((tmp_path / "audit.jsonl").read_text().splitlines()[0])
    assert started["kind"] == "run_started"
    assert started["extra"]["format"] == "petri-decide/audit@1"
    assert started["extra"]["writer"] == writer()


# -- future versions are refused with a clear error -----------------------------------


def test_a_checkpoint_written_by_a_newer_version_is_refused():
    store = MemoryCheckpointStore()
    orchestrator = _orchestrator(store)
    orchestrator.run(TEXT, run_id="r1")
    saved = store.load("r1")
    saved.update(format="petri-decide/checkpoint@4", format_version=4, writer="petri-decide 9.0.0")
    store.save("r1", saved)
    with pytest.raises(CheckpointError, match=r"checkpoint format @4 was written by a newer"):
        orchestrator.resume("r1")


def test_a_receipt_written_by_a_newer_version_is_refused(tmp_path):
    receipts = FileReceiptStore(tmp_path)
    receipts.begin("k")
    path = next(tmp_path.glob("*.json"))
    raw = json.loads(path.read_text())
    raw.update(format="petri-decide/receipt@2", format_version=2)
    path.write_text(json.dumps(raw))
    with pytest.raises(ReceiptError, match="receipt format @2 was written by a newer"):
        receipts.get("k")
    raw.update(format="petri-decide/other@1")
    path.write_text(json.dumps(raw))
    with pytest.raises(ReceiptError, match="unexpected content"):
        receipts.get("k")


def test_an_audit_written_by_a_newer_version_is_not_verified():
    sink = MemoryAuditSink()
    Orchestrator(TEMPLATE, audit=sink, audit_key_env=None).run(TEXT)
    events = [event.to_dict() for event in sink.events]
    events[0]["extra"]["format"] = "petri-decide/audit@2"
    # Unkeyed chain: recompute the hashes so that only the format differs.
    from petri_decide.audit.chain import AuditHasher

    hasher, previous = AuditHasher(), None
    for event in events:
        event["prev_hash"] = previous
        event["hash"] = hasher.event_hash(event)
        previous = event["hash"]
    report = verify_audit(events, key_env=None)
    assert not report.ok
    assert any("audit format @2 was written by a newer" in e for e in report.errors)


def test_an_audit_head_written_by_a_newer_version_is_reported(tmp_path):
    with JsonlAuditSink(tmp_path / "audit.jsonl") as sink:
        Orchestrator(TEMPLATE, audit=sink, audit_key_env=None).run(TEXT)
    head = json.loads((tmp_path / "audit.jsonl.head").read_text())
    head.update(format="petri-decide/audit-head@2", format_version=2)
    report = verify_audit(tmp_path / "audit.jsonl", key_env=None, head=head)
    assert not report.ok
    assert any(e.startswith("audit head: audit-head format @2") for e in report.errors)
    head.update(format="petri-decide/other@1")
    report = verify_audit(tmp_path / "audit.jsonl", key_env=None, head=head)
    assert "audit head: unknown format" in report.errors
    head.update(format="petri-decide/audit-head@1", instances=[])
    report = verify_audit(tmp_path / "audit.jsonl", key_env=None, head=head)
    assert "audit head: unknown format" in report.errors


def test_calibration_and_bias_written_by_a_newer_version_are_refused():
    calibration = {"format": "petri-decide/conformal@3", "mode": "lac"}
    with pytest.raises(ValueError, match="conformal format @3 was written by a newer"):
        ConformalCalibration.from_dict(calibration)
    with pytest.raises(ValueError, match="unknown calibration format"):
        ConformalCalibration.from_dict({"format": "other"})
    with pytest.raises(ValueError, match="label-bias format @2 was written by a newer"):
        LabelBias.from_dict({"format": "petri-decide/label-bias@2", "offsets": {}})
    with pytest.raises(ValueError, match="unknown label bias format"):
        LabelBias.from_dict(["not a mapping"])


# -- 0.8.1 files: read, resumed, migrated ---------------------------------------------


def test_the_0_8_1_fixtures_are_really_0_8_1_files():
    for name in ("compat-interrupted", "compat-finished"):
        saved = json.loads((FIXTURES / "checkpoints" / f"{name}.json").read_text())
        assert saved["format"] == "petri-decide/checkpoint@2"
        assert saved["petri_decide"] == "0.8.1"
        assert "generation" not in saved and "format_version" not in saved
    head = json.loads((FIXTURES / "audit.jsonl.head").read_text())
    assert set(head) == {"format", "instances"}


def test_an_interrupted_0_8_1_run_is_resumed_by_the_current_version(compat):
    store = FileCheckpointStore(compat / "checkpoints")
    assert store.load_freshness("compat-interrupted") is None
    with JsonlAuditSink(compat / "audit.jsonl") as audit:
        result = _orchestrator(store, audit).resume("compat-interrupted")
    assert result.final_state == "deployed"
    assert result.path == ("route_llm", "run_llm", "approve")
    saved = store.load("compat-interrupted")
    assert saved["format"] == "petri-decide/checkpoint@3" and saved["finished"]
    assert saved["migrated_from"] == "petri-decide/checkpoint@2"
    record = store.load_freshness("compat-interrupted")
    assert record["generation"] == saved["generation"] and record["finished"]
    # The audit written by 0.8.1 then by the current version verifies as one file.
    report = verify_audit(compat / "audit.jsonl", key=KEY, key_env=None)
    assert report.ok, report.errors
    resumed = [
        json.loads(line)
        for line in (compat / "audit.jsonl").read_text().splitlines()
        if json.loads(line)["kind"] == "run_resumed"
    ]
    assert [event["extra"] for event in resumed] == [{"checkpoint_generation": 0}]


def test_a_finished_0_8_1_run_is_read_without_replay(compat):
    store = FileCheckpointStore(compat / "checkpoints")
    sink = MemoryAuditSink()
    result = _orchestrator(store, sink).resume("compat-finished")
    assert result.final_state == "deployed" and result.calls == 0
    assert sink.events == []
    assert store.load("compat-finished")["format"] == "petri-decide/checkpoint@2"  # untouched


def test_0_8_1_receipts_and_audit_are_read(compat):
    receipt = FileReceiptStore(compat / "receipts").get("compat-finished:run_llm:0")
    assert receipt is not None and receipt.done and receipt.value == "ok"
    report = verify_audit(compat / "audit.jsonl", key=KEY, key_env=None, allow_incomplete=True)
    assert report.ok, report.errors
    assert report.runs == {"compat-interrupted": "incomplet", "compat-finished": "terminé"}


def test_an_earlier_0_8_1_checkpoint_is_refused_once_the_store_is_migrated(compat):
    store = FileCheckpointStore(compat / "checkpoints")
    # Migration checks each run against its audit (required since the review round).
    orchestrator = _orchestrator(store, JsonlAuditSink(compat / "audit.jsonl"))
    assert orchestrator.migrate_checkpoints() == ["compat-finished", "compat-interrupted"]
    assert orchestrator.migrate_checkpoints() == []  # already in the current format
    for run_id in ("compat-finished", "compat-interrupted"):
        saved = store.load(run_id)
        assert saved["format"] == "petri-decide/checkpoint@3"
        assert saved["migrated_from"] == "petri-decide/checkpoint@2"
        assert store.load_freshness(run_id)["generation"] == saved["generation"] == 1
    finished = store.load("compat-finished")
    assert finished["finished"] and finished["text"] == ""  # still redacted
    # Earlier signed 0.8.1 checkpoint of the finished run put back: refused.
    earlier = json.loads((compat / "compat-finished.earlier.json").read_text())
    store.save("compat-finished", earlier)
    with pytest.raises(StaleCheckpointError, match="outdated checkpoint"):
        orchestrator.resume("compat-finished")
    # The migrated interrupted run resumes normally.
    assert orchestrator.resume("compat-interrupted").final_state == "deployed"
    orchestrator.close()


def test_without_its_audit_an_earlier_0_8_1_checkpoint_is_still_caught_by_verify_audit(compat):
    # Stricter since the review round: with the run's audit configured, this resumption
    # is refused (tests/test_freshness_audit.py). Remaining limit: a resumption whose
    # audit goes to another file (rotation, other destination) cannot read it; the
    # verification of the complete audit still reports the replay.
    store = FileCheckpointStore(compat / "checkpoints")
    earlier = json.loads((compat / "compat-finished.earlier.json").read_text())
    store.save("compat-finished", earlier)
    with JsonlAuditSink(compat / "rotated.jsonl") as audit:
        _orchestrator(store, audit).resume("compat-finished")
    whole = compat / "whole.jsonl"
    whole.write_text((compat / "audit.jsonl").read_text() + (compat / "rotated.jsonl").read_text())
    report = verify_audit(whole, key=KEY, key_env=None, allow_incomplete=True)
    assert not report.ok
    assert any("event after run_finished" in e for e in report.errors)


def test_migration_checks_like_a_resumption(compat):
    store = FileCheckpointStore(compat / "checkpoints")
    other_key = Orchestrator(
        TEMPLATE,
        checkpoints=store,
        audit=JsonlAuditSink(compat / "audit.jsonl"),
        audit_key="synthetic-test-only-other-key-9a8b7c6d5e4f3a2b1c0d9e8f7a6b",
        audit_key_env=None,
    )
    with pytest.raises(CheckpointError, match="another audit key"):
        other_key.migrate_checkpoints(["compat-interrupted"])
    other_key.close()
    assert store.load("compat-interrupted")["format"] == "petri-decide/checkpoint@2"
    with pytest.raises(CheckpointError, match="unknown run"):
        _orchestrator(store).migrate_checkpoints(["absent"])
    with pytest.raises(CheckpointError, match="no checkpoint store"):
        Orchestrator(TEMPLATE, audit_key_env=None).migrate_checkpoints()


def test_cli_migrate_checkpoints(compat, monkeypatch):
    monkeypatch.setenv("PETRI_AUDIT_KEY", KEY)
    out, err = io.StringIO(), io.StringIO()
    args = ["migrate-checkpoints", str(TEMPLATE), "--checkpoints", str(compat / "checkpoints")]
    assert main([*args, "--json"], out=out, err=err) == 2  # audit required since the review
    assert "--allow-unchecked" in err.getvalue()
    args += ["--audit", str(compat / "audit.jsonl")]
    out, err = io.StringIO(), io.StringIO()
    assert main([*args, "--json"], out=out, err=err) == 0, err.getvalue()
    assert json.loads(out.getvalue())["migrated"] == ["compat-finished", "compat-interrupted"]
    out = io.StringIO()
    assert main(args, out=out, err=err) == 0
    assert out.getvalue().startswith("0 checkpoint(s) migrated")
    missing = ["migrate-checkpoints", str(TEMPLATE), "--checkpoints", str(compat / "absent")]
    assert main(missing, out=out, err=err) == 2
    assert "checkpoint directory not found" in err.getvalue()
