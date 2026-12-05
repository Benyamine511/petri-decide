"""Second round (SecOps counter-review of 0.6.0, N1 and N5): every executor is guarded.

Red on the first round of 0.6.0 (995a08f): the egress guard only covered ``openai``, ``pydantic-ai`` and
executors with ``sends_to_llm = True``. A plain Python function, the integration shown
first in the README (``executors={"llm": analyze}``), received personal data again
through every path that the first round of 0.6.0 had closed for the built-in executors (second label,
fallback, error route, flag without constraint, error feedback, hook rewrite, ``data``,
tampered checkpoint), and ``verify`` said nothing. A workflow without routing point had no
protective detector at all (N5).

Now every executor is guarded unless it declares ``sends_to_llm = False`` (local code) or
is exempted explicitly (``egress_exempt``, ``egress_guard=False``, ``egress_guard: false``
in YAML); ``verify`` lists every executor left unguarded.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
from pathlib import Path

import pytest
import yaml

from petri_decide import ExecutionError, FileCheckpointStore, Orchestrator, RunError
from petri_decide.audit.chain import canonical_json

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = yaml.safe_load((ROOT / "examples" / "workflow.yaml").read_text(encoding="utf-8"))
EMAIL = "jean.dupont@exemple.fr"
PII_TEXT = f"Compare les offres A et B et recommande la meilleure. Écrire à {EMAIL}"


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


def function_llm(sent: list[str]):
    """README pattern: a function that would call an LLM SDK with the text and data."""

    def analyze(task):
        task.charge(1)
        sent.append(task.text + "\n" + json.dumps(dict(task.data), default=str))
        return "ok"

    return analyze


def _leaked(sent: list[str]) -> bool:
    return any(EMAIL in item for item in sent)


def _backup_route(reference: dict) -> None:
    reference["net"]["transitions"]["route_backup"] = {"pre": {"request": 1}, "post": {"llm": 1}}
    reference["net"]["max_calls"] = 3


def test_fallback_to_a_function_executor_does_not_leak(reference):
    _backup_route(reference)
    reference["routing"]["fallback"] = "route_backup"
    reference["routing"]["constraints"] = [
        {"when": "pii", "forbid": ["simple", "complexe", "humain"]}
    ]
    sent: list[str] = []
    orch = Orchestrator(reference, executors={"llm": function_llm(sent)}, audit_key_env=None)
    result = orch.run(PII_TEXT)
    assert not _leaked(sent)
    assert any("EgressBlocked" in error for error in result.errors)


def test_flag_without_constraint_does_not_leak_to_a_function(reference):
    reference["routing"]["constraints"] = []
    sent: list[str] = []
    orch = Orchestrator(reference, executors={"llm": function_llm(sent)}, audit_key_env=None)
    orch.run(PII_TEXT)
    assert not _leaked(sent)


def test_second_label_on_the_function_transition_does_not_leak(reference):
    labels = reference["routing"]["labels"]
    labels["analyse"] = {"transition": "route_llm", "keywords": ["compar", "analys"]}
    labels["complexe"]["keywords"] = ["recommand"]
    sent: list[str] = []
    orch = Orchestrator(reference, executors={"llm": function_llm(sent)}, audit_key_env=None)
    orch.run("Compare et analyse les offres A et B. Contact " + EMAIL)
    assert not _leaked(sent)


def test_error_route_to_a_function_does_not_leak(reference):
    _backup_route(reference)
    reference["routing"]["error"] = "route_backup"
    sent: list[str] = []
    orch = Orchestrator(reference, executors={"llm": function_llm(sent)}, audit_key_env=None)
    orch.run(PII_TEXT + "\x07")
    assert not _leaked(sent)


def test_data_sent_to_a_function_executor_is_checked(reference):
    sent: list[str] = []
    orch = Orchestrator(reference, executors={"llm": function_llm(sent)}, audit_key_env=None)
    orch.run("Compare les offres A et B", data={"client": {"contact": EMAIL}})
    assert not _leaked(sent)


def test_hook_rewrite_before_a_function_executor_does_not_leak(reference):
    reference["net"]["transitions"]["route_llm"]["hook"] = "reveal"

    def reveal(task):
        task.text += " " + task.data.pop("client_email")

    sent: list[str] = []
    orch = Orchestrator(
        reference,
        executors={"llm": function_llm(sent)},
        hooks={"reveal": reveal},
        audit_key_env=None,
    )
    orch.run("Compare les offres A et B", data={"client_email": EMAIL})
    assert not _leaked(sent)


def test_error_feedback_to_a_function_executor_does_not_leak():
    def crm_lookup(task):
        raise ExecutionError(f"CRM lookup failed for {task.data['client_email']}")

    crm_lookup.sends_to_llm = False  # local code: declared, so not guarded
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
    sent: list[str] = []
    orch = Orchestrator(
        config, executors={"crm": crm_lookup, "llm": function_llm(sent)}, audit_key_env=None
    )
    result = orch.run("Compare les offres A et B", data={"client_email": EMAIL})
    assert not _leaked(sent)
    assert "llm_failed" in result.path


def test_tampered_checkpoint_without_key_does_not_leak_to_a_function(reference, tmp_path):
    human_reviews_the_fallback(reference)
    store = FileCheckpointStore(tmp_path)

    def crash(task):
        raise KeyboardInterrupt("reviewer killed")

    orch = Orchestrator(
        reference,
        executors={"llm": function_llm([])},
        human=crash,
        checkpoints=store,
        audit_key_env=None,
    )
    with pytest.raises(KeyboardInterrupt):
        orch.run(PII_TEXT, run_id="victim")
    path = tmp_path / "victim.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    state["marking"] = {"llm": 1, "used_llm": 1, "budget_llm": 1}
    body = json.loads(json.dumps({k: v for k, v in state.items() if k != "mac"}))

    state["mac"] = "sha256:" + hashlib.sha256(canonical_json(body).encode()).hexdigest()
    path.write_text(json.dumps(state), encoding="utf-8")
    sent: list[str] = []
    resumed = Orchestrator(
        reference, executors={"llm": function_llm(sent)}, checkpoints=store, audit_key_env=None
    )
    with contextlib.suppress(RunError):
        resumed.resume("victim", force_config=True)
    assert not _leaked(sent)


def test_clean_text_still_reaches_a_function_executor(reference):
    sent: list[str] = []
    orch = Orchestrator(reference, executors={"llm": function_llm(sent)}, audit_key_env=None)
    result = orch.run("Compare les offres A et B et recommande la meilleure.")
    assert "run_llm" in result.path and len(sent) == 1


def test_explicit_opt_out_and_verify_warning(reference):
    reference["routing"]["constraints"] = []
    sent: list[str] = []
    orch = Orchestrator(
        reference,
        executors={"llm": function_llm(sent)},
        audit_key_env=None,
        egress_exempt=["llm"],
    )
    warnings = orch.verify(smoke=False).warnings
    assert any("'llm'" in w and "without egress guard" in w for w in warnings), warnings
    orch.run(PII_TEXT)
    assert _leaked(sent)


def test_local_executor_declared_with_sends_to_llm_false_is_reported(reference):
    reference["routing"]["constraints"] = []
    sent: list[str] = []
    local = function_llm(sent)
    local.sends_to_llm = False
    orch = Orchestrator(reference, executors={"llm": local}, audit_key_env=None)
    warnings = orch.verify(smoke=False).warnings
    assert any("'llm'" in w and "sends_to_llm = False" in w for w in warnings), warnings


def test_verify_warns_for_an_unguarded_yaml_python_executor(reference, tmp_path):
    module = tmp_path / "my_llm.py"
    module.write_text("def analyze(task):\n    return 'ok'\n", encoding="utf-8")
    reference["executors"]["llm"] = {
        "type": "python",
        "callable": "my_llm:analyze",
        "egress_guard": False,
    }
    config = tmp_path / "workflow.yaml"
    config.write_text(yaml.safe_dump(reference, allow_unicode=True), encoding="utf-8")
    orch = Orchestrator(str(config), audit_key_env=None)
    warnings = orch.verify(smoke=False).warnings
    assert any("'llm'" in w and "without egress guard" in w for w in warnings), warnings


def test_workflow_without_routing_point_is_guarded_by_the_builtin_pii_detector():
    """N5: no routing point, no detector declared: the built-in ``pii`` detector guards."""
    config = {
        "name": "direct",
        "net": {
            "places": ["request", "done"],
            "initial": {"request": 1},
            "terminal": ["done"],
            "max_fires": 5,
            "max_calls": 1,
            "transitions": {
                "run_llm": {
                    "pre": {"request": 1},
                    "post": {"done": 1},
                    "executor": "llm",
                    "max_calls": 1,
                }
            },
        },
        "executors": {"llm": {"type": "echo"}},
    }
    sent: list[str] = []
    orch = Orchestrator(config, executors={"llm": function_llm(sent)}, audit_key_env=None)
    warnings = orch.verify(smoke=False).warnings
    assert any("built-in pii detector" in w for w in warnings), warnings
    with pytest.raises(RunError, match="EgressBlocked"):
        orch.run(PII_TEXT)
    assert not _leaked(sent)
