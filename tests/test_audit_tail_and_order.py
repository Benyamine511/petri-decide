"""Second round of 0.6.0 (SecOps F1/N6): tail truncation and reordering of runs.

The first round of 0.6.0 detected a whole run deleted in the middle of an instance, but neither the
deletion of its last run(s) (tail truncation) nor runs moved out of order. Now:

* each instance emits its ``run_started`` in the order of ``instance_seq``, and
  ``verify_audit`` refuses runs out of that order;
* :class:`JsonlAuditSink` keeps the head of each instance (last ``instance_seq`` and
  the hash of its ``run_started``) in ``FILE.head``; ``verify_audit`` reads it next to
  the file (or from ``head=``) and reports the runs missing at the end.
"""

from __future__ import annotations

import json
import secrets
from pathlib import Path

from helpers import TEMPLATE
from petri_decide import JsonlAuditSink, MemoryAuditSink, Orchestrator, verify_audit
from petri_decide.cli import main

COMPLEX = "Compare les offres A et B et recommande la meilleure."
KEY = secrets.token_urlsafe(32)


def ok_llm(task):
    task.charge(1)
    return "ok"


def _runs(path: Path, count: int = 3, prefix: str = "r") -> list[str]:
    with JsonlAuditSink(path) as sink:
        orch = Orchestrator(TEMPLATE, executors={"llm": ok_llm}, audit=sink, audit_key=KEY)
        for i in range(1, count + 1):
            orch.run(COMPLEX, run_id=f"{prefix}{i}")
    return path.read_text(encoding="utf-8").splitlines()


def _write(path: Path, lines: list[str]) -> None:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_reordered_runs_are_refused():
    sink = MemoryAuditSink()
    orch = Orchestrator(TEMPLATE, executors={"llm": ok_llm}, audit=sink, audit_key=KEY)
    for i in (1, 2, 3):
        orch.run(COMPLEX, run_id=f"r{i}")
    events = [e.to_dict() for e in sink.events]
    assert verify_audit(events, key=KEY).ok
    moved = [e for e in events if e["run_id"] == "r3"] + [e for e in events if e["run_id"] != "r3"]
    report = verify_audit(moved, key=KEY)
    assert not report.ok
    assert any("order" in e for e in report.errors), report.errors


def test_concurrent_runs_stay_in_order(tmp_path):
    path = tmp_path / "audit.jsonl"
    with JsonlAuditSink(path, fsync=False) as sink:
        orch = Orchestrator(TEMPLATE, executors={"llm": ok_llm}, audit=sink, audit_key=KEY)
        results = orch.run_many([COMPLEX] * 40, concurrency=8)
    assert all(r.final_state == "deployed" for r in results)
    report = verify_audit(path, key=KEY)
    assert report.ok, report.errors


def test_sink_keeps_the_head_of_each_instance(tmp_path):
    path = tmp_path / "audit.jsonl"
    lines = _runs(path)
    head = json.loads((tmp_path / "audit.jsonl.head").read_text(encoding="utf-8"))
    assert head["format"] == "petri-decide/audit-head@1"
    (instance, entry), *others = head["instances"].items()
    assert not others
    assert entry["instance_seq"] == 3 and entry["run_id"] == "r3"
    started = [json.loads(line) for line in lines if json.loads(line)["kind"] == "run_started"]
    assert entry["hash"] == started[-1]["hash"]
    assert started[-1]["extra"]["instance"] == instance


def test_deleting_the_last_run_is_detected(tmp_path):
    path = tmp_path / "audit.jsonl"
    lines = _runs(path)
    _write(path, [line for line in lines if json.loads(line)["run_id"] != "r3"])
    report = verify_audit(path, key=KEY)
    assert not report.ok
    assert any("3" in e and "head" in e for e in report.errors), report.errors


def test_deleting_the_last_two_runs_is_detected(tmp_path):
    path = tmp_path / "audit.jsonl"
    lines = _runs(path, count=4)
    _write(path, [line for line in lines if json.loads(line)["run_id"] in ("r1", "r2")])
    report = verify_audit(path, key=KEY)
    assert not report.ok
    assert any("[3, 4]" in e for e in report.errors), report.errors


def test_head_given_explicitly_for_a_copied_file(tmp_path):
    path = tmp_path / "audit.jsonl"
    lines = _runs(path)
    copy = tmp_path / "elsewhere.jsonl"
    _write(copy, lines[: -sum(1 for line in lines if json.loads(line)["run_id"] == "r3")])
    assert verify_audit(copy, key=KEY).ok  # no head next to the copy: limit, warned
    report = verify_audit(copy, key=KEY, head=tmp_path / "audit.jsonl.head")
    assert not report.ok


def test_replaced_last_run_does_not_match_the_head(tmp_path):
    path = tmp_path / "audit.jsonl"
    lines = _runs(path)
    other = _runs(tmp_path / "other.jsonl", count=3, prefix="x")
    kept = [line for line in lines if json.loads(line)["run_id"] != "r3"]
    # The head is rewritten by hand with the number but not the hash of a valid event.
    head_path = tmp_path / "audit.jsonl.head"
    head = json.loads(head_path.read_text(encoding="utf-8"))
    (instance,) = head["instances"]
    head["instances"][instance]["hash"] = json.loads(other[0])["hash"]
    head_path.write_text(json.dumps(head), encoding="utf-8")
    _write(path, lines)
    report = verify_audit(path, key=KEY)
    assert not report.ok and any("head" in e for e in report.errors), report.errors
    assert kept  # (r1, r2 unchanged)


def test_intact_file_with_its_head_verifies_and_warns_about_rollback(tmp_path):
    path = tmp_path / "audit.jsonl"
    _runs(path)
    report = verify_audit(path, key=KEY)
    assert report.ok, report.errors
    assert any("write-once" in w for w in report.warnings)


def test_cli_audit_verify_accepts_a_head(tmp_path, capsys, monkeypatch):
    path = tmp_path / "audit.jsonl"
    lines = _runs(path)
    copy = tmp_path / "copy.jsonl"
    _write(copy, [line for line in lines if json.loads(line)["run_id"] != "r3"])
    monkeypatch.setenv("PETRI_AUDIT_KEY", KEY)
    code = main(["audit-verify", str(copy), "--head", str(tmp_path / "audit.jsonl.head")])
    assert code != 0


def test_export_sorted_by_run_needs_ordered_false():
    sink = MemoryAuditSink()
    orch = Orchestrator(TEMPLATE, executors={"llm": ok_llm}, audit=sink, audit_key=KEY)
    for i in range(1, 6):
        orch.run(COMPLEX, run_id=f"z{6 - i}")  # run ids sort in reverse order of start
    events = sorted((e.to_dict() for e in sink.events), key=lambda e: (e["run_id"], e["seq"]))
    report = verify_audit(events, key=KEY)
    assert not report.ok and any("ordered=False" in e for e in report.errors)
    relaxed = verify_audit(events, key=KEY, ordered=False)
    assert relaxed.ok, relaxed.errors
    assert any("not checked" in w for w in relaxed.warnings)
