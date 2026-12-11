"""I1: audit chained per run, HMAC-SHA256 with a key, ``audit-verify`` verification.

In 0.3.0, events were not chained: lines of the audit file could be deleted, modified or
reordered without anything reporting it, and the bare SHA-256 fingerprints of a short
request could be found with a dictionary.

The new APIs are looked up inside the tests (``_api()``) so that each test fails
individually on a version that does not have them.
"""

from __future__ import annotations

import io
import itertools
import json
import sqlite3
from contextlib import closing

import pytest

import petri_decide
from helpers import TEMPLATE
from petri_decide import (
    ConfigError,
    DbApiAuditSink,
    JsonlAuditSink,
    MemoryAuditSink,
    MemoryCheckpointStore,
    Orchestrator,
)
from petri_decide.audit import sha256_text
from petri_decide.cli import main

COMPLEX = "Compare les offres A et B et recommande la meilleure."
KEY = "clé-de-test-audit-0123456789-abcdef"
OTHER_KEY = "une-autre-clé-de-test-9876543210"


def _api():
    return petri_decide.verify_audit


def _cli(*args):
    out, err = io.StringIO(), io.StringIO()
    code = main([str(a) for a in args], out=out, err=err)
    return code, out.getvalue() + err.getvalue()


@pytest.fixture(autouse=True)
def _no_ambient_key(monkeypatch):
    monkeypatch.delenv("PETRI_AUDIT_KEY", raising=False)


def _write_audit(path, **kwargs):
    with Orchestrator(TEMPLATE, audit=JsonlAuditSink(path), **kwargs) as orch:
        orch.run(COMPLEX, run_id="a")
        orch.run("Bonjour", run_id="b")
    return path.read_text(encoding="utf-8").splitlines()


def _lines_of(lines, run_id):
    return [i for i, line in enumerate(lines) if json.loads(line)["run_id"] == run_id]


# -- chaining ------------------------------------------------------------------------


def test_events_are_chained_by_default():
    memory = MemoryAuditSink()
    Orchestrator(TEMPLATE, audit=memory).run(COMPLEX, run_id="r")
    events = memory.events
    assert events[0].prev_hash is None
    for previous, event in itertools.pairwise(events):
        assert event.prev_hash == previous.hash
    assert all(e.hash and e.hash.startswith("sha256:") for e in events)
    report = _api()(events)
    assert report.ok, report.errors
    assert not report.keyed and report.runs == {"r": "terminé"}


def test_healthy_file_passes_cli(tmp_path):
    path = tmp_path / "audit.jsonl"
    _write_audit(path)
    code, text = _cli("audit-verify", path)
    assert code == 0, text
    assert "INTACT" in text and "without key" in text  # documented warning


def _delete_middle(lines):
    idx = _lines_of(lines, "a")
    return [line for i, line in enumerate(lines) if i != idx[2]]


def _modify(field, value):
    def change(lines):
        idx = _lines_of(lines, "a")
        lines = list(lines)
        data = json.loads(lines[idx[1]])
        data[field] = value
        lines[idx[1]] = json.dumps(data, ensure_ascii=False, sort_keys=True)
        return lines

    return change


def _swap(lines):
    idx = _lines_of(lines, "a")
    lines = list(lines)
    lines[idx[1]], lines[idx[2]] = lines[idx[2]], lines[idx[1]]
    return lines


def _truncate_run(lines):
    idx = _lines_of(lines, "b")
    return lines[: idx[-1]]  # run_finished of run b deleted


def _delete_first(lines):
    return lines[1:]


def _duplicate(lines):
    return [*lines[:2], lines[1], *lines[2:]]


def _cut_line(lines):
    return [*lines[:-1], lines[-1][: len(lines[-1]) // 2]]


def _reorder_seq(lines):
    """Swap of the seq values (and nothing else): the fingerprint gives the edit away."""
    idx = _lines_of(lines, "a")
    lines = list(lines)
    one, two = json.loads(lines[idx[1]]), json.loads(lines[idx[2]])
    one["seq"], two["seq"] = two["seq"], one["seq"]
    lines[idx[1]] = json.dumps(two, ensure_ascii=False, sort_keys=True)
    lines[idx[2]] = json.dumps(one, ensure_ascii=False, sort_keys=True)
    return lines


TAMPERING = {
    "deletion": _delete_middle,
    "modify-transition": _modify("transition", "deploy"),
    "modify-score": _modify("score", 0.99),
    "modify-content-hash": _modify("input_hash", sha256_text("autre")),
    "reordering": _swap,
    "reordering-seq": _reorder_seq,
    "truncated-run": _truncate_run,
    "delete-first": _delete_first,
    "duplication": _duplicate,
    "cut-line": _cut_line,
}


@pytest.mark.parametrize("name", sorted(TAMPERING))
def test_tampering_is_detected(tmp_path, name):
    path = tmp_path / "audit.jsonl"
    lines = _write_audit(path)
    assert _api()(path).ok
    path.write_text("\n".join(TAMPERING[name](lines)) + "\n", encoding="utf-8")
    report = _api()(path)
    assert not report.ok and report.errors
    code, text = _cli("audit-verify", path)
    assert code == 1 and "ALTERED" in text


def test_incomplete_run_can_be_accepted_explicitly(tmp_path):
    path = tmp_path / "audit.jsonl"
    lines = _truncate_run(_write_audit(path))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    report = _api()(path, allow_incomplete=True)
    assert report.ok and report.runs["b"] == "incomplet"
    assert any("incomplet" in w for w in report.warnings)
    assert _cli("audit-verify", path, "--allow-incomplete")[0] == 0


def test_file_from_0_3_0_is_reported_as_unchained():
    event = {"run_id": "r", "seq": 1, "kind": "run_started", "input_hash": "sha256:x"}
    report = _api()([event])
    assert not report.ok and "unchained" in report.errors[0]


def test_sql_payloads_verify(tmp_path):
    database = tmp_path / "audit.db"
    sql = DbApiAuditSink(lambda: sqlite3.connect(database))
    orch = Orchestrator(TEMPLATE, audit=sql)
    orch.run_many([COMPLEX, "Bonjour", COMPLEX], concurrency=3)
    sql.close()
    with closing(sqlite3.connect(database)) as conn:
        rows = conn.execute("SELECT payload FROM petri_decide_audit ORDER BY run_id, seq")
        # Sorted by run, not in emission order (second round of 0.6.0: order checked).
        report = _api()((json.loads(payload) for (payload,) in rows), ordered=False)
    assert report.ok, report.errors
    assert len(report.runs) == 3


def test_interleaved_parallel_runs_verify(tmp_path):
    path = tmp_path / "audit.jsonl"
    with Orchestrator(TEMPLATE, audit=JsonlAuditSink(path)) as orch:
        orch.run_many([COMPLEX] * 6, concurrency=6)
    report = _api()(path)
    assert report.ok, report.errors
    assert len(report.runs) == 6


# -- audit key (HMAC) ----------------------------------------------------------------


def test_key_from_environment_signs_chain_and_content_hashes(tmp_path, monkeypatch):
    monkeypatch.setenv("PETRI_AUDIT_KEY", KEY)
    memory = MemoryAuditSink()
    orch = Orchestrator(TEMPLATE, audit=memory)
    result = orch.run("Bonjour", run_id="r")
    events = memory.events
    assert all(e.hash.startswith("hmac-sha256:") for e in events)
    # No more dictionary attack on a short request.
    assert {e.input_hash for e in events} != {sha256_text("Bonjour")}
    assert all(e.input_hash.startswith("hmac-sha256:") for e in events)
    hashes = [e.content_hash for e in events if e.content_hash]
    hashes += [e.output_hash for e in events if e.output_hash]
    assert hashes and all(h.startswith("hmac-sha256:") for h in hashes)
    assert all(d.content_hash.startswith("hmac-sha256:") for d in result.decisions)
    assert orch.provenance["audit_chain"] == "hmac-sha256"
    assert _api()(events).ok


def test_error_hash_is_keyed():
    memory = MemoryAuditSink()

    def failing(task):
        raise RuntimeError("panne (message à ne pas exposer)")

    orch = Orchestrator(TEMPLATE, audit=memory, executors={"llm": failing}, audit_key=KEY)
    orch.run(COMPLEX, run_id="r")  # run_llm has a failure transition
    hashes = [e.error_hash for e in memory.events if e.error_hash]
    assert hashes and all(h.startswith("hmac-sha256:") for h in hashes)


def test_keyed_file_needs_the_right_key(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    _write_audit(path, audit_key=KEY)
    verify = _api()
    assert verify(path, key=KEY).ok
    missing = verify(path)
    assert not missing.ok and "PETRI_AUDIT_KEY" in missing.errors[0]
    assert not verify(path, key=OTHER_KEY).ok
    monkeypatch.setenv("AUDIT_KEY_PROD", KEY)
    assert _cli("audit-verify", path, "--key-env", "AUDIT_KEY_PROD")[0] == 0
    assert _cli("audit-verify", path)[0] == 1


def test_rewriting_the_whole_file_is_caught_only_with_a_key(tmp_path):
    """An attacker recomputes the whole chain with SHA-256 after an edit."""
    from petri_decide.audit import AuditHasher

    path = tmp_path / "audit.jsonl"
    lines = _write_audit(path, audit_key=KEY)
    plain = AuditHasher(None)
    forged, last = [], {}
    for line in lines:
        data = json.loads(line)
        data["transition"] = data.get("transition") and "deploy"
        data.pop("transition") if data["transition"] is None else None
        data["prev_hash"] = last.get(data["run_id"])
        if data["prev_hash"] is None:
            data.pop("prev_hash")
        data["hash"] = plain.event_hash(data)
        last[data["run_id"]] = data["hash"]
        forged.append(json.dumps(data, ensure_ascii=False, sort_keys=True))
    path.write_text("\n".join(forged) + "\n", encoding="utf-8")
    with_key = _api()(path, key=KEY)
    assert not with_key.ok and "downgrade" in with_key.errors[0]
    # Second round of 0.6.0: the head kept next to the file still has the signed hash of
    # the last run_started, so the rewrite is caught even without key...
    assert not _api()(path).ok
    # ...unless the head is rewritten (or deleted) too: documented limit without a key.
    path.with_name(path.name + ".head").unlink()
    without_key = _api()(path)
    assert without_key.ok
    assert any("complete rewrite" in w for w in without_key.warnings)


def test_key_is_never_written_or_shown(tmp_path, monkeypatch):
    monkeypatch.setenv("PETRI_AUDIT_KEY", KEY)
    path = tmp_path / "audit.jsonl"
    store = MemoryCheckpointStore()
    with Orchestrator(TEMPLATE, audit=JsonlAuditSink(path), checkpoints=store) as orch:
        result = orch.run(COMPLEX, run_id="r")
    texts = [
        path.read_text(encoding="utf-8"),
        json.dumps(store.load("r"), ensure_ascii=False, default=repr),
        json.dumps(result.to_dict(), ensure_ascii=False, default=repr),
        repr(orch.provenance),
        repr(vars(orch)),
        _cli("audit-verify", path, "--json")[1],
    ]
    assert not any(KEY in text for text in texts)


def test_short_key_is_refused_without_revealing_it(monkeypatch):
    monkeypatch.setenv("PETRI_AUDIT_KEY", "court-123")
    with pytest.raises(ConfigError, match="audit key too short") as info:
        Orchestrator(TEMPLATE)
    assert "court-123" not in str(info.value) and "PETRI_AUDIT_KEY" in str(info.value)
    # Can be disabled explicitly.
    Orchestrator(TEMPLATE, audit_key_env=None)
    _api()  # the verification API exists


# -- resumption ----------------------------------------------------------------------


class Crash(BaseException):
    pass


class CrashAfter:
    """Destination that abruptly stops the process after the n-th event
    (the event is already written by the previous destination)."""

    def __init__(self, n):
        self.n = n
        self.seen = 0

    def emit(self, event):
        self.seen += 1
        if self.seen == self.n:
            raise Crash()


def test_resume_extends_the_chain_and_the_file_verifies(tmp_path):
    path = tmp_path / "audit.jsonl"
    store = MemoryCheckpointStore()
    sink = JsonlAuditSink(path)
    with pytest.raises(Crash):
        Orchestrator(TEMPLATE, audit=[sink, CrashAfter(3)], checkpoints=store, audit_key=KEY).run(
            COMPLEX, run_id="r"
        )
    incomplete = _api()(path, key=KEY)
    assert not incomplete.ok and incomplete.runs == {"r": "incomplet"}
    with Orchestrator(TEMPLATE, audit=sink, checkpoints=store, audit_key=KEY) as orch:
        orch.resume("r")
    report = _api()(path, key=KEY)
    assert report.ok, report.errors
    assert report.runs == {"r": "terminé"}
    assert report.interrupted.get("r", 0) >= 1  # interrupted step reported
    assert any("interrupted" in w for w in report.warnings)


def test_resume_with_another_key_is_refused(tmp_path):
    store = MemoryCheckpointStore()

    def broken(task):
        raise Crash()

    with pytest.raises(Crash):
        Orchestrator(TEMPLATE, checkpoints=store, human=broken, audit_key=KEY).run(
            COMPLEX, run_id="r"
        )
    for other in ({"audit_key": OTHER_KEY}, {}):
        with pytest.raises(petri_decide.CheckpointError, match="audit key") as info:
            Orchestrator(TEMPLATE, checkpoints=store, **other).resume("r")
        assert KEY not in str(info.value) and OTHER_KEY not in str(info.value)
    result = Orchestrator(TEMPLATE, checkpoints=store, audit_key=KEY).resume("r")
    assert result.final_state == "deployed"


def test_cli_run_uses_the_environment_key(tmp_path, monkeypatch):
    monkeypatch.setenv("PETRI_AUDIT_KEY", KEY)
    path = tmp_path / "audit.jsonl"
    code, _ = _cli("run", TEMPLATE, COMPLEX, "--audit", path, "--allow-approve-all")
    assert code == 0
    assert '"hash": "hmac-sha256:' in path.read_text(encoding="utf-8")
    assert _cli("audit-verify", path)[0] == 0
