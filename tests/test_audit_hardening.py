"""0.5.1: audit and runtime hardening (SecOps M5, I8, F1, F4, F5, F7; RevueCode m6, m11).

Red on 0.5.0: without key the audit held plain SHA-256 of the request (reversible by
dictionary for a phone number), nothing warned about it, a weak key such as ``"k" * 32``
was accepted, a whole run could be deleted from the audit unnoticed, ``base_url`` accepted
``file:`` and plain HTTP to a remote host, finished checkpoints kept the raw request, and
``assert`` statements guarded production invariants.
"""

from __future__ import annotations

import ast
import json
import logging
from pathlib import Path

import pytest

from helpers import TEMPLATE
from petri_decide import (
    ConfigError,
    FileCheckpointStore,
    JsonlAuditSink,
    MemoryAuditSink,
    OpenAICompatible,
    Orchestrator,
    verify_audit,
)
from petri_decide.audit import sha256_text
from petri_decide.cli import main
from petri_decide.doctor import diagnose

ROOT = Path(__file__).resolve().parents[1]
PHONE = "Rappelle-moi au 06 12 34 56 78"
KEY = "test-audit-key-0123456789abcdef"  # test value, not a secret
COMPLEX = "Compare les offres A et B et recommande la meilleure."


def _events(sink: MemoryAuditSink) -> list[dict]:
    return [e.to_dict() for e in sink.events]


# -- M5 / m11: unkeyed audit ---------------------------------------------------------------


def test_unkeyed_audit_holds_no_reversible_fingerprint():
    sink = MemoryAuditSink()
    orch = Orchestrator(TEMPLATE, audit=sink, audit_key_env=None)
    orch.run(PHONE)
    dumped = json.dumps(_events(sink))
    assert sha256_text(PHONE) not in dumped
    assert sha256_text(PHONE.split(" au ")[1]) not in dumped
    for event in _events(sink):
        assert event["input_hash"] == "unkeyed"
        assert "content_hash" not in event and "error_hash" not in event
    assert verify_audit(sink.events, key_env=None).ok


def test_keyed_audit_keeps_hmac_fingerprints():
    sink = MemoryAuditSink()
    Orchestrator(TEMPLATE, audit=sink, audit_key=KEY).run(PHONE)
    assert all(e["input_hash"].startswith("hmac-sha256:") for e in _events(sink))


def test_unkeyed_audit_is_reported(caplog):
    with caplog.at_level(logging.WARNING, logger="petri_decide"):
        orch = Orchestrator(TEMPLATE, audit=MemoryAuditSink(), audit_key_env=None)
    assert any("audit key" in r.getMessage() for r in caplog.records)
    warnings = orch.verify(smoke=False).warnings
    assert any("audit" in w and "PETRI_AUDIT_KEY" in w for w in warnings), warnings


def test_no_warning_without_audit_sink(caplog):
    with caplog.at_level(logging.WARNING, logger="petri_decide"):
        Orchestrator(TEMPLATE, audit_key_env=None)
    assert not any("audit key" in r.getMessage() for r in caplog.records)


def test_require_audit_key_refuses_to_start_without_key():
    with pytest.raises(ConfigError, match="audit key"):
        Orchestrator(TEMPLATE, audit=MemoryAuditSink(), audit_key_env=None, require_audit_key=True)
    Orchestrator(TEMPLATE, audit=MemoryAuditSink(), audit_key=KEY, require_audit_key=True)


def test_cli_run_warns_or_refuses_without_key(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("PETRI_AUDIT_KEY", raising=False)
    audit = tmp_path / "audit.jsonl"
    args = ["run", str(TEMPLATE), COMPLEX, "--audit", str(audit), "--allow-approve-all"]
    assert main(args) == 0
    assert "PETRI_AUDIT_KEY" in capsys.readouterr().err
    assert main([*args, "--require-audit-key"]) == 2
    assert "audit key" in capsys.readouterr().err


# -- I8: key strength ----------------------------------------------------------------------


@pytest.mark.parametrize("weak", ["k" * 32, "abababababababababab", "0000000000000000"])
def test_trivial_audit_key_is_refused(weak):
    with pytest.raises(ConfigError, match="entropy") as info:
        Orchestrator(TEMPLATE, audit_key=weak)
    assert weak not in str(info.value)


def test_doctor_warns_on_a_low_entropy_key(monkeypatch):
    # accepted (about 73 estimated bits), but weak; "abcdefgh-abcdefgh-abcd" is refused
    # since the second round of 0.5.1 (sequences).
    monkeypatch.setenv("PETRI_AUDIT_KEY", "Kq3-Vz8-Lm2-Wx5-Rt9")
    checks = [(c.status, c.message) for c in diagnose().checks if c.name == "audit key"]
    assert any(s == "warn" and "entropy" in m for s, m in checks), checks
    assert not any("Kq3" in m for _, m in checks)


# -- F1: whole-run deletion and cross-file replay ------------------------------------------


def _three_runs(path: Path, prefix: str = "r") -> list[str]:
    sink = JsonlAuditSink(path)
    orch = Orchestrator(TEMPLATE, audit=sink, audit_key=KEY)
    for run_id in (f"{prefix}1", f"{prefix}2", f"{prefix}3"):
        orch.run(COMPLEX, run_id=run_id)
    sink.close()
    return path.read_text(encoding="utf-8").splitlines()


def test_deleting_a_whole_run_is_detected(tmp_path):
    lines = _three_runs(tmp_path / "a.jsonl")
    kept = [line for line in lines if json.loads(line)["run_id"] != "r2"]
    (tmp_path / "cut.jsonl").write_text("\n".join(kept) + "\n", encoding="utf-8")
    report = verify_audit(tmp_path / "cut.jsonl", key=KEY)
    assert not report.ok
    assert any("missing" in e and "run" in e for e in report.errors), report.errors


def test_replaying_a_run_in_another_file_is_detected(tmp_path):
    lines = _three_runs(tmp_path / "a.jsonl")
    other = _three_runs(tmp_path / "b.jsonl", prefix="b")
    stolen = [line for line in lines if json.loads(line)["run_id"] == "r2"]
    # r2 of file a copied as is (valid signatures, same key) into file b.
    (tmp_path / "b.jsonl").write_text("\n".join(other + stolen) + "\n", encoding="utf-8")
    report = verify_audit(tmp_path / "b.jsonl", key=KEY)
    assert not report.ok, report


def test_intact_multi_run_audit_still_verifies(tmp_path):
    _three_runs(tmp_path / "a.jsonl")
    report = verify_audit(tmp_path / "a.jsonl", key=KEY)
    assert report.ok, report.errors


# -- F4: base_url ---------------------------------------------------------------------------


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/v1", "example.com/v1"])
def test_base_url_scheme_is_checked(url):
    with pytest.raises(ValueError, match="base_url"):
        OpenAICompatible("m", base_url=url)


def test_plain_http_to_a_remote_host_is_refused():
    with pytest.raises(ValueError, match="https"):
        OpenAICompatible("m", base_url="http://api.example.com/v1")
    OpenAICompatible("m", base_url="http://api.example.com/v1", allow_insecure_http=True)


@pytest.mark.parametrize(
    "url", ["http://localhost:11434/v1", "http://127.0.0.1:8000/v1", "http://[::1]:8000/v1"]
)
def test_local_http_and_remote_https_are_accepted(url):
    OpenAICompatible("m", base_url=url)
    OpenAICompatible("m", base_url="https://api.example.com/v1")


def test_yaml_base_url_is_checked(tmp_path):
    import yaml

    cfg = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
    cfg["executors"]["llm"] = {
        "type": "openai",
        "model": "m",
        "base_url": "http://api.example.com/v1",
    }
    with pytest.raises(ConfigError, match="https"):
        Orchestrator(cfg, audit_key_env=None)
    cfg["executors"]["llm"]["allow_insecure_http"] = True
    Orchestrator(cfg, audit_key_env=None)


# -- F5: finished checkpoints ----------------------------------------------------------------


def test_finished_checkpoint_drops_the_raw_request_by_default(tmp_path):
    store = FileCheckpointStore(tmp_path)
    Orchestrator(TEMPLATE, checkpoints=store, audit_key_env=None).run(PHONE, run_id="r")
    saved = store.load("r")
    assert saved["finished"] and PHONE not in json.dumps(saved)
    kept = Orchestrator(
        TEMPLATE, checkpoints=store, audit_key_env=None, keep_finished_data=True
    ).run(PHONE, run_id="r2")
    assert kept.final_state and PHONE in json.dumps(store.load("r2"))


# -- F7 / m6: no assert in production code ---------------------------------------------------


def test_no_assert_statement_in_the_package():
    found = [
        f"{path.relative_to(ROOT)}:{node.lineno}"
        for path in sorted((ROOT / "src" / "petri_decide").rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Assert)
    ]
    assert found == []
