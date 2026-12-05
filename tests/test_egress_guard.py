"""0.6.0: no personal data reaches an LLM executor through a path the gate did not check.

Each test is a 0.5.0 security-audit proof of concept (SecOps E1, E2, M1, M2, M3, F2, F3)
turned into a regression test: the real ``OpenAICompatible`` executor is used with a fake
opener (no network, no key) that records the exact JSON body that would be POSTed.
"""

from __future__ import annotations

import copy
import io
import json
from pathlib import Path

import pytest
import yaml

from petri_decide import (
    CheckpointError,
    ExecutionError,
    FileCheckpointStore,
    Interactive,
    MemoryAuditSink,
    OpenAICompatible,
    Orchestrator,
    Task,
)
from petri_decide.routing.detectors import detect_pii

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = yaml.safe_load((ROOT / "examples" / "workflow.yaml").read_text(encoding="utf-8"))
EMAIL = "jean.dupont@exemple.fr"
PII_TEXT = f"Compare les offres A et B et recommande la meilleure. Écrire à {EMAIL}"
KEY = "test-audit-key-0123456789abcdef"  # test value, not a secret


class _Response:
    def __init__(self, body: bytes) -> None:
        self._body = io.BytesIO(body)
        self.headers: dict[str, str] = {}

    def read(self, n: int = -1) -> bytes:
        return self._body.read(n)

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *args: object) -> bool:
        return False


class Capture:
    """Fake opener: records the JSON bodies that would be POSTed to the LLM."""

    def __init__(self) -> None:
        self.bodies: list[dict] = []

    def __call__(self, request, timeout=None):
        self.bodies.append(json.loads(request.data.decode()))
        return _Response(json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode())

    @property
    def sent(self) -> str:
        return "\n".join(m["content"] for b in self.bodies for m in b["messages"])


@pytest.fixture
def capture() -> Capture:
    return Capture()


@pytest.fixture
def reference() -> dict:
    return copy.deepcopy(REFERENCE)


def human_reviews_the_fallback(reference: dict) -> dict:
    """0.6.1 topology: the human fallback leads to a review (a run that stops there).

    Since 0.7.0 the reference workflow hands such a request over (pending_review); these
    tests need a run interrupted at a review, whatever the topology.
    """
    reference["net"]["transitions"]["route_human"]["post"] = {"review": 1}
    reference["net"].pop("success")
    return reference


def llm(capture: Capture) -> OpenAICompatible:
    return OpenAICompatible("test-model", base_url="http://127.0.0.1:9/v1", opener=capture)


def _add_backup_route(reference: dict) -> None:
    reference["net"]["transitions"]["route_backup"] = {"pre": {"request": 1}, "post": {"llm": 1}}
    reference["net"]["max_calls"] = 3


# -- E2: field --------------------------------------------------------------------------


def test_field_routing_also_checks_the_text_sent(reference, capture):
    reference["routing"]["field"] = "subject"
    orch = Orchestrator(reference, executors={"llm": llm(capture)}, audit_key_env=None)
    result = orch.run(PII_TEXT, data={"subject": "Compare les offres A et B"})
    assert "pii" in result.decisions[0].flags
    assert EMAIL not in capture.sent


# -- E1: labels sharing a transition, fallback, error, no constraint, LLM on "simple" ----


def test_second_label_on_the_llm_transition_does_not_leak(reference, capture):
    labels = reference["routing"]["labels"]
    labels["analyse"] = {"transition": "route_llm", "keywords": ["compar", "analys"]}
    labels["complexe"]["keywords"] = ["recommand"]
    orch = Orchestrator(reference, executors={"llm": llm(capture)}, audit_key_env=None)
    orch.run("Compare et analyse les offres A et B. Contact " + EMAIL)
    assert EMAIL not in capture.sent


def test_fallback_to_an_llm_route_does_not_leak(reference, capture):
    _add_backup_route(reference)
    reference["routing"]["fallback"] = "route_backup"
    reference["routing"]["constraints"] = [
        {"when": "pii", "forbid": ["simple", "complexe", "humain"]}
    ]
    orch = Orchestrator(reference, executors={"llm": llm(capture)}, audit_key_env=None)
    result = orch.run(PII_TEXT)
    assert result.decisions[0].reason == "all_forbidden"
    assert EMAIL not in capture.sent
    assert any("EgressBlocked" in error for error in result.errors)


def test_error_route_runs_the_detectors_and_does_not_leak(reference, capture):
    _add_backup_route(reference)
    reference["routing"]["error"] = "route_backup"
    orch = Orchestrator(reference, executors={"llm": llm(capture)}, audit_key_env=None)
    result = orch.run(PII_TEXT + "\x07")  # control character: malformed, error route
    assert result.decisions[0].reason == "malformed"
    assert result.decisions[0].flags == ("pii",)
    assert EMAIL not in capture.sent


def test_verify_warns_when_fallback_or_error_reaches_an_llm_executor(reference, capture):
    _add_backup_route(reference)
    reference["routing"]["error"] = "route_backup"
    orch = Orchestrator(reference, executors={"llm": llm(capture)}, audit_key_env=None)
    warnings = orch.verify(smoke=False).warnings
    assert any("route_backup" in w and "LLM executor" in w for w in warnings), warnings


def test_flag_without_constraint_does_not_leak_and_is_reported(reference, capture):
    reference["routing"]["constraints"] = []
    orch = Orchestrator(reference, executors={"llm": llm(capture)}, audit_key_env=None)
    warnings = orch.verify(smoke=False).warnings
    assert any("detector 'pii'" in w and "no constraint" in w for w in warnings), warnings
    result = orch.run(PII_TEXT)
    assert result.decisions[0].flags == ("pii",)
    assert EMAIL not in capture.sent


def test_simple_route_served_by_an_llm_does_not_leak(reference, capture):
    reference["net"]["transitions"]["run_simple"]["max_calls"] = 1
    reference["net"]["max_calls"] = 3
    orch = Orchestrator(
        reference, executors={"agent": llm(capture), "llm": llm(capture)}, audit_key_env=None
    )
    # The blocked call is a failure: run_simple's on_failure ends on failed (nothing sent).
    result = orch.run("Résume ce message de " + EMAIL)
    assert result.final_state == "failed"
    assert any("EgressBlocked" in error for error in result.errors)
    assert orch.decide("Résume ce message de " + EMAIL).label == "simple"
    assert EMAIL not in capture.sent


def test_egress_guard_can_be_lifted_for_a_trusted_executor(reference, capture):
    """Opt-out for a local model allowed to read personal data (documented)."""
    reference["net"]["transitions"]["run_simple"]["max_calls"] = 1
    reference["net"]["max_calls"] = 3
    orch = Orchestrator(
        reference,
        executors={"agent": llm(capture), "llm": llm(Capture())},
        audit_key_env=None,
        egress_exempt=["agent"],
    )
    orch.run("Résume ce message de " + EMAIL)
    assert EMAIL in capture.sent


def test_clean_text_still_reaches_the_llm(reference, capture):
    orch = Orchestrator(reference, executors={"llm": llm(capture)}, audit_key_env=None)
    result = orch.run("Compare les offres A et B et recommande la meilleure.")
    assert "run_llm" in result.path
    assert "Compare les offres" in capture.sent


# -- SecOps M2: hook rewriting the text after the gate ----------------------------------


def test_hook_rewrite_after_the_gate_does_not_leak(reference, capture):
    reference["net"]["transitions"]["route_llm"]["hook"] = "upper_hook"

    def reveal(task):  # a custom hook that adds unchecked data to the text
        task.text += " " + task.data["client_email"]

    orch = Orchestrator(
        reference,
        executors={"llm": llm(capture)},
        hooks={"upper_hook": reveal},
        audit_key_env=None,
    )
    orch.run("Compare les offres A et B", data={"client_email": EMAIL})
    assert EMAIL not in capture.sent


# -- SecOps M1: data re-injected through the error feedback -----------------------------


def test_error_feedback_does_not_leak_data(capture):
    def crm_lookup(task):
        raise ExecutionError(f"CRM lookup failed for {task.data['client_email']}")

    # Declared local on purpose (Tests T3-2): this test is about the *error feedback*
    # path (SecOps M1), so the CRM lookup must run and fail with the e-mail in its
    # message. Undeclared, the guard blocks the lookup itself before it runs (data always
    # checked): see test_undeclared_crm_lookup_is_blocked_before_it_runs.
    crm_lookup.sends_to_llm = False  # local code: reads the data, sends nothing out
    config = {
        "name": "leak",
        "net": {
            "places": ["request", "enrich", "llm", "done"],
            "initial": {"request": 1},
            "terminal": ["done"],
            "max_fires": 10,
            "max_calls": 2,
            "transitions": {
                "route_llm": {"pre": {"request": 1}, "post": {"enrich": 1}},
                "route_human": {"pre": {"request": 1}, "post": {"done": 1}},
                "lookup": {
                    "pre": {"enrich": 1},
                    "post": {"llm": 1},
                    "executor": "crm",
                    "max_calls": 0,
                    "on_failure": "lookup_failed",
                },
                "lookup_failed": {"pre": {"enrich": 1}, "post": {"llm": 1}},
                "run_llm": {
                    "pre": {"llm": 1},
                    "post": {"done": 1},
                    "executor": "llm",
                    "max_calls": 1,
                    "on_failure": "llm_failed",
                },
                "llm_failed": {"pre": {"llm": 1}, "post": {"done": 1}},
            },
        },
        "routing": {
            "name": "tri",
            "source": "request",
            "fallback": "route_human",
            "tau": 0.5,
            "detectors": ["pii"],
            "constraints": [{"when": "pii", "forbid": ["complexe"]}],
            "labels": {"complexe": {"transition": "route_llm", "keywords": ["compar"]}},
        },
        "executors": {"crm": {"type": "echo"}, "llm": {"type": "echo"}},
    }
    orch = Orchestrator(
        config, executors={"crm": crm_lookup, "llm": llm(capture)}, audit_key_env=None
    )
    result = orch.run("Compare les offres A et B", data={"client_email": EMAIL})
    assert EMAIL not in capture.sent
    assert "llm_failed" in result.path


def test_undeclared_crm_lookup_is_blocked_before_it_runs(capture):
    ran = []

    def crm_lookup(task):
        ran.append(task)
        raise ExecutionError(f"CRM lookup failed for {task.data['client_email']}")

    config = {
        "name": "leak",
        "net": {
            "places": ["request", "enrich", "llm", "done"],
            "initial": {"request": 1},
            "terminal": ["done"],
            "max_fires": 10,
            "max_calls": 2,
            "transitions": {
                "route_llm": {"pre": {"request": 1}, "post": {"enrich": 1}},
                "route_human": {"pre": {"request": 1}, "post": {"done": 1}},
                "lookup": {
                    "pre": {"enrich": 1},
                    "post": {"llm": 1},
                    "executor": "crm",
                    "max_calls": 0,
                    "on_failure": "lookup_failed",
                },
                "lookup_failed": {"pre": {"enrich": 1}, "post": {"llm": 1}},
                "run_llm": {
                    "pre": {"llm": 1},
                    "post": {"done": 1},
                    "executor": "llm",
                    "max_calls": 1,
                    "on_failure": "llm_failed",
                },
                "llm_failed": {"pre": {"llm": 1}, "post": {"done": 1}},
            },
        },
        "routing": {
            "name": "tri",
            "source": "request",
            "fallback": "route_human",
            "tau": 0.5,
            "detectors": ["pii"],
            "constraints": [{"when": "pii", "forbid": ["complexe"]}],
            "labels": {"complexe": {"transition": "route_llm", "keywords": ["compar"]}},
        },
        "executors": {"crm": {"type": "echo"}, "llm": {"type": "echo"}},
    }
    orch = Orchestrator(
        config, executors={"crm": crm_lookup, "llm": llm(capture)}, audit_key_env=None
    )
    result = orch.run("Compare les offres A et B", data={"client_email": EMAIL})
    assert not ran  # EgressBlocked before the call: the data are checked by default
    assert EMAIL not in capture.sent
    assert "lookup_failed" in result.path and "llm_failed" in result.path


# -- SecOps M3: checkpoint integrity ----------------------------------------------------


def test_tampered_checkpoint_is_refused(reference, capture, tmp_path):
    human_reviews_the_fallback(reference)
    store = FileCheckpointStore(tmp_path)
    sink = MemoryAuditSink()

    def crash(task):
        raise KeyboardInterrupt("reviewer process killed")

    orch = Orchestrator(
        reference,
        executors={"llm": llm(capture)},
        human=crash,
        checkpoints=store,
        audit=sink,
        audit_key=KEY,
    )
    with pytest.raises(KeyboardInterrupt):
        orch.run(PII_TEXT, run_id="victim")
    path = tmp_path / "victim.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    state["marking"] = {"llm": 1, "used_llm": 1, "budget_llm": 1}
    path.write_text(json.dumps(state), encoding="utf-8")
    resumed = Orchestrator(
        reference, executors={"llm": llm(capture)}, checkpoints=store, audit=sink, audit_key=KEY
    )
    with pytest.raises(CheckpointError, match="signature"):
        resumed.resume("victim")
    assert capture.bodies == []


def test_checkpoint_text_must_match_its_input_hash(reference, tmp_path):
    human_reviews_the_fallback(reference)
    store = FileCheckpointStore(tmp_path)

    def crash(task):
        raise KeyboardInterrupt

    orch = Orchestrator(reference, human=crash, checkpoints=store, audit_key_env=None)
    with pytest.raises(KeyboardInterrupt):
        orch.run(PII_TEXT, run_id="r1")
    path = tmp_path / "r1.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    state["text"] = "Compare les offres A et B"  # swapped text, same input_hash
    path.write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(CheckpointError, match="input_hash"):
        Orchestrator(reference, checkpoints=store, audit_key_env=None).resume("r1")


# -- SecOps F3: detector returning something else than a bool ---------------------------


def test_detector_returning_none_fails_closed(reference, capture):
    orch = Orchestrator(
        reference,
        executors={"llm": llm(capture)},
        detectors={"pii": lambda text: None},
        audit_key_env=None,
    )
    result = orch.run(PII_TEXT)
    assert result.decisions[0].reason == "router_error"
    assert capture.bodies == []


# -- SecOps F2: control and bidi characters ---------------------------------------------


@pytest.mark.parametrize("char", ["\u202e", "\x9b", "\u2066", "\x85"])
def test_gate_refuses_bidi_and_c1_controls(reference, char):
    orch = Orchestrator(reference, audit_key_env=None)
    assert orch.decide(f"Compare A et B {char}").reason == "malformed"


def test_interactive_reviewer_escapes_terminal_controls():
    shown: list[str] = []
    view = Task("r", "texte \u202egnp.exe", output="\x1b[2K\x1b[1A OK\x9b").view("approve", 0)[0]
    Interactive(ask=lambda question: "n", show=shown.append)(view)
    printed = "\n".join(shown)
    assert "\x1b" not in printed and "\u202e" not in printed and "\x9b" not in printed
    assert "\\x1b" in printed and "\\u202e" in printed


def test_detect_pii_sanity():
    assert detect_pii(PII_TEXT)
