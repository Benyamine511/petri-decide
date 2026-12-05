"""I5 (c): a failing router or a hook that raises no longer crash the run, and
``verify`` reports the decision points without an ``error`` transition.

In 0.3.0: ``verify`` answered ``ok`` without a warning while a malformed input stopped the
run (``MalformedInput``); a router out of contract (``ContractViolation``) or a hook that
raises (``KeyError``) crashed the run.
"""

from __future__ import annotations

import pytest

from helpers import TEMPLATE, FixedRouter, load_yaml
from petri_decide import JsonlAuditSink, MalformedInput, MemoryAuditSink, Orchestrator
from petri_decide.audit import verify_audit

SECRET_MESSAGE = "détail interne du routeur 4242"


def _without_error():
    config = load_yaml(TEMPLATE)
    del config["routing"]["error"]
    return config


def test_verify_warns_about_points_without_error_transition():
    report = Orchestrator(_without_error(), require_verified=False).verify(smoke=False)
    assert report.ok
    assert any("without an error transition" in w and "'tri'" in w for w in report.warnings)
    healthy = Orchestrator(TEMPLATE).verify(smoke=False)
    assert not any("without an error transition" in w for w in healthy.warnings)


def test_malformed_input_without_error_transition_still_stops_the_run():
    with pytest.raises(MalformedInput, match="empty input"):
        Orchestrator(_without_error()).run("")


class Broken:
    def probabilities(self, text, labels, instruction):
        raise RuntimeError(SECRET_MESSAGE)


@pytest.mark.parametrize(
    ("router", "error_type"),
    [
        (Broken(), "RuntimeError"),
        (FixedRouter({"simple": 0.7, "complexe": 0.7, "humain": 0.0}), "ContractViolation"),
        (FixedRouter({"simple": 1.0}), "ContractViolation"),  # missing labels
    ],
)
def test_router_failure_goes_to_fallback_and_is_traced(tmp_path, router, error_type):
    memory = MemoryAuditSink()
    path = tmp_path / "audit.jsonl"
    with Orchestrator(TEMPLATE, router=router, audit=[memory, JsonlAuditSink(path)]) as orch:
        result = orch.run("Bonjour")
    assert result.final_state == "pending_review"  # handed to a human (0.7.0)
    assert result.path[0] == "route_human"  # fallback of the point
    decision = result.decisions[0]
    assert decision.reason == "router_error" and decision.label is None
    assert any(error_type in e for e in result.errors)
    event = next(e for e in memory.events if e.kind == "decision")
    assert event.reason == "router_error" and event.error_type == error_type
    assert event.error_hash is None  # no reversible fingerprint without key (0.6.0)
    assert SECRET_MESSAGE not in path.read_text(encoding="utf-8")
    assert verify_audit(path).ok


def test_router_failure_with_audit_key_uses_hmac(monkeypatch):
    memory = MemoryAuditSink()
    key = "clé-de-test-audit-0123456789-abcdef"
    Orchestrator(TEMPLATE, router=Broken(), audit=memory, audit_key=key).run("Bonjour")
    event = next(e for e in memory.events if e.kind == "decision")
    assert event.error_hash.startswith("hmac-sha256:")
    assert event.content_hash.startswith("hmac-sha256:")


def test_hook_failure_is_traced_and_the_run_continues(tmp_path):
    config = load_yaml(TEMPLATE)
    config["net"]["transitions"]["approve"]["hook"] = "boom"

    def boom(task):
        raise KeyError("bug")

    memory = MemoryAuditSink()
    path = tmp_path / "audit.jsonl"
    with Orchestrator(config, hooks={"boom": boom}, audit=[memory, JsonlAuditSink(path)]) as orch:
        result = orch.run("Résume ce paragraphe.")  # reaches the review (0.7.0)
    assert result.final_state == "deployed"
    assert any("hook boom" in e and "KeyError" in e for e in result.errors)
    failed = [e for e in memory.events if e.kind == "hook_failed"]
    assert len(failed) == 1
    assert failed[0].transition == "approve" and failed[0].error_type == "KeyError"
    assert failed[0].extra == {"hook": "boom"}
    assert memory.events[-1].kind == "run_finished"
    assert verify_audit(path).ok
