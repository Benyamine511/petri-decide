"""Success states (0.7.0): a failure, a blocked call or an empty output is never a success.

Red on 0.6.1: in the reference workflow an LLM that always fails ended on ``deployed``
(failure, retry, give up, review, automatic approval), and in the claims example a
failing payment ended on ``paid`` through the manager's automatic approval; an approved
over-limit claim reached ``paid`` without any payment being executed.

Rules checked:

* ``net.success`` names the success states; ``verify`` proves that each one is reached
  only after a **confirming** execution succeeded, with no executor failure since then.
  A list confirms with any successful execution; a mapping names the confirming
  transitions (executions or business outcomes). A human approval never confirms;
* ``require_output: true`` turns an empty output into a failure (``on_failure``);
* ``approve_all`` warns at load time unless ``trial_only: true`` says it is a trial;
* the reference and claims workflows no longer end on a success after a failure.
"""

from __future__ import annotations

import sys
import warnings

import pytest

import petri_decide
from helpers import CLAIMS, CLAIMS_DIR, TEMPLATE, base_config, load_yaml
from petri_decide import ConfigError, ExecutionError, Orchestrator, load_config, verify_net
from petri_decide import verify as verify_module


def violations(config):
    # Name read at run time: red on assertions on 0.6.1, not on import.
    kind = verify_module.SUCCESS_UNCONFIRMED
    return [v for v in verify_net(load_config(config).net).violations if v.kind == kind]


def test_a_human_approval_never_turns_a_failure_into_a_success():
    config = base_config()
    config["net"]["success"] = ["done"]
    # Only the failure leads to the review here (the fallback rejects).
    config["net"]["transitions"]["to_review"]["post"] = {"rejected": 1}
    found = violations(config)
    assert found, "execute_failed -> review -> approve -> done must be refused"
    assert any("execute_failed" in v.witness and "approve" in v.witness for v in found)


def test_success_states_need_a_successful_execution():
    config = base_config()
    config["net"]["success"] = ["done"]
    # The failure now ends on rejected and the fallback no longer reaches done.
    config["net"]["transitions"]["execute_failed"]["post"] = {"rejected": 1}
    config["net"]["transitions"]["approve"]["post"] = {"rejected": 1}
    assert violations(config) == []
    report = verify_net(load_config(config).net)
    assert report.ok and set(report.final_states) == {"done", "rejected"}


def test_a_path_without_execution_does_not_confirm():
    config = base_config()
    config["net"]["success"] = ["done"]
    config["net"]["transitions"]["execute_failed"]["post"] = {"rejected": 1}
    found = violations(config)
    assert found and all("execute" not in v.witness for v in found)  # to_review -> approve


def test_a_mapping_names_the_confirming_transitions():
    config = base_config()
    config["net"]["transitions"]["execute_failed"]["post"] = {"rejected": 1}
    config["net"]["transitions"]["approve"]["post"] = {"rejected": 1}
    config["net"]["success"] = {"done": ["execute"]}
    assert violations(config) == []
    config["executors"]["other"] = {"type": "echo"}
    config["net"]["places"].append("checked")
    tr = config["net"]["transitions"]
    tr["go"]["post"] = {"checked": 1}
    tr["check"] = {
        "pre": {"checked": 1},
        "post": {"done": 1},
        "executor": "other",
        "outcomes": {"skip": "skip_check"},
    }
    tr["skip_check"] = {"pre": {"checked": 1}, "post": {"done": 1}}
    tr["execute"]["pre"] = {"work": 1}
    # "check" is not a confirming transition: done reached without "execute".
    assert violations(config)
    config["net"]["success"] = {"done": ["check", "skip_check", "execute"]}
    assert violations(config) == []


@pytest.mark.parametrize(
    ("success", "message"),
    [
        (["nowhere"], "unknown place"),
        (["work"], "not a terminal place"),
        ({"done": ["missing"]}, "unknown transition"),
        ({"done": ["approve"]}, "an execution or a business outcome"),
        ({"done": ["execute_failed"]}, "an execution or a business outcome"),
        ("done", "list or a mapping"),
    ],
)
def test_success_is_validated(success, message):
    config = base_config()
    config["net"]["success"] = success
    with pytest.raises(ConfigError, match=message):
        load_config(config)


def test_an_empty_output_is_a_failure_when_an_output_is_required():
    config = base_config()
    config["net"]["transitions"]["execute"]["require_output"] = True
    config["humans"] = {"default": {"type": "reject_all"}}

    def run(output):
        def worker(task):
            return output

        worker.sends_to_llm = False
        return Orchestrator(config, executors={"worker": worker}).run("calcul 1 + 1")

    for empty in (None, "", "   ", {}, [], ()):
        result = run(empty)
        assert result.path[-2:] == ("execute_failed", "reject"), empty
        assert "empty output" in result.errors[-1]
    assert run({"total": 2}).path[-1] == "execute"


def test_require_output_is_reserved_for_executions():
    config = base_config()
    config["net"]["transitions"]["go"]["require_output"] = True
    with pytest.raises(ConfigError, match="require_output"):
        load_config(config)


def test_approve_all_warns_unless_it_is_declared_a_trial():
    config = base_config()
    with pytest.warns(petri_decide.AutoApprovalWarning, match="approve_all"):
        Orchestrator(config)  # implicit default reviewer
    config["humans"] = {"default": {"type": "approve_all"}}
    with pytest.warns(petri_decide.AutoApprovalWarning, match="trial_only"):
        Orchestrator(config)
    config["humans"] = {"default": {"type": "approve_all", "trial_only": True}}
    with warnings.catch_warnings():
        warnings.simplefilter("error", petri_decide.AutoApprovalWarning)
        Orchestrator(config)


def failing(message):
    def executor(task):
        raise ExecutionError(message)

    executor.sends_to_llm = False
    return executor


def test_reference_workflow_never_succeeds_after_a_failure():
    report = verify_net(load_config(TEMPLATE).net)
    assert report.ok and not report.violations
    orchestrator = Orchestrator(TEMPLATE, executors={"llm": failing("provider down")})
    result = orchestrator.run("Compare les offres A et B et recommande la meilleure.")
    assert result.final_state == "failed" and result.output is None
    # A request carrying personal data is not sent to the LLM: handed to a human.
    result = orchestrator.run("Compare les offres et réponds à jean.dupont@exemple.fr", data={})
    assert result.final_state == "pending_review"


def test_reference_workflow_blocked_by_the_egress_guard_does_not_succeed():
    def llm(task):  # a model call: guarded
        return "answer"

    orchestrator = Orchestrator(TEMPLATE, executors={"llm": llm})
    result = orchestrator.run(
        "Compare les offres A et B et recommande la meilleure.",
        data={"client": "jean.dupont@exemple.fr"},
    )
    assert result.final_state == "failed"
    assert any("EgressBlocked" in error for error in result.errors)


@pytest.fixture
def claims(monkeypatch):
    monkeypatch.syspath_prepend(str(CLAIMS_DIR))
    sys.modules.pop("claims_executors", None)
    yield load_yaml(CLAIMS)
    sys.modules.pop("claims_executors", None)


def claims_run(config, executors=None, *, text="Bris de glace sur le pare-brise.", amount=300):
    orchestrator = Orchestrator(load_config(config, base_dir=CLAIMS_DIR), executors=executors or {})
    return orchestrator.run(text, data={"montant": amount})


def test_claims_workflow_is_proven(claims):
    report = verify_net(load_config(claims, base_dir=CLAIMS_DIR).net)
    assert report.ok and not report.violations
    assert "payment_failed" in report.final_states


def test_a_failing_payment_never_ends_on_paid(claims):
    down = failing("bank timeout")
    result = claims_run(claims, {"payment": down})
    assert result.final_state == "payment_failed"
    # Over the limit, approved by the manager, then the payment fails: not paid either.
    result = claims_run(claims, {"payment_over_limit": down}, amount=50_000)
    assert result.final_state == "payment_failed"


def test_paid_only_after_a_payment_was_executed(claims):
    import claims_executors

    calls = []

    def recorded(name):
        def executor(task):
            calls.append(task.transition)
            return getattr(claims_executors, name)(task)

        executor.sends_to_llm = False
        return executor

    executors = {
        "payment": recorded("payment"),
        "payment_over_limit": recorded("payment_over_limit"),
    }
    result = claims_run(claims, executors, amount=300)
    assert result.final_state == "paid" and calls == ["pay_claim"]
    calls.clear()
    # Over the limit: business outcome, manager approval, then the payment is executed.
    result = claims_run(claims, executors, amount=50_000)
    assert result.final_state == "paid" and calls == ["pay_claim", "pay_approved"]


def test_claims_example_has_no_automatic_approval(claims):
    assert all(spec.get("type") != "approve_all" for spec in claims["humans"].values())
