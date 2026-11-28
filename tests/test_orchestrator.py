"""Orchestrator: results, provenance, executor outcomes, hooks, safeguards."""

import json
import sys

import pytest

from helpers import CLAIMS, CLAIMS_DIR, TEMPLATE, FixedRouter, base_config, cycle_config, load_yaml
from petri_decide import (
    ConfigError,
    ContractViolation,
    ExecutionError,
    MalformedInput,
    Orchestrator,
    Outcome,
    RunError,
    VerificationError,
    load_config,
)


def test_result_and_provenance():
    orch = Orchestrator(TEMPLATE)
    result = orch.run("Résume ce texte.")
    assert result.ok and result.final_state == "deployed"
    assert result.fires == len(result.path) == 3
    provenance = result.provenance
    assert provenance["verified"] is True and provenance["config_hash"] == orch.config.fingerprint
    assert provenance["routers"]["tri"]["type"] == "keyword"
    assert provenance["executors"]["agent"] == {"type": "echo"}
    json.dumps(result.to_dict())


def test_decide_only():
    orch = Orchestrator(TEMPLATE)
    assert orch.decide("Compare A et B").label == "complexe"
    with pytest.raises(ConfigError, match="unknown"):
        orch.decide("x", point="nope")
    from helpers import fan_config

    with pytest.raises(ConfigError, match="no decision point"):
        Orchestrator(fan_config(), executors={"ea": lambda t: 1, "eb": lambda t: 2}).decide("x")


def run_base(executor, cfg=None):
    return Orchestrator(cfg or base_config(), executors={"worker": executor}).run("calcul du total")


def test_success_failure_and_outcomes():
    assert run_base(lambda t: "ok").path == ("go", "execute")

    def failing(task):
        raise ExecutionError("invalide")

    failed = run_base(failing)
    assert failed.path == ("go", "execute_failed", "approve")
    assert failed.errors == ("execute: ExecutionError: invalide",)

    contained = run_base(lambda t: 1 / 0)
    assert "ZeroDivisionError" in contained.errors[0]

    cfg = base_config()
    cfg["net"]["transitions"]["execute"]["outcomes"] = {"refus": "execute_refused"}
    cfg["net"]["transitions"]["execute_refused"] = {"pre": {"work": 1}, "post": {"rejected": 1}}
    refused = run_base(lambda t: Outcome("refus", "trop cher"), cfg)
    assert (refused.final_state, refused.path[-1], refused.output) == (
        "rejected",
        "execute_refused",
        "trop cher",
    )

    unknown = run_base(lambda t: Outcome("autre"), cfg)
    assert unknown.path[1] == "execute_failed" and "not declared" in unknown.errors[0]


def test_failure_without_on_failure_is_a_run_error():
    cfg = base_config()
    del cfg["net"]["transitions"]["execute"]["on_failure"]
    del cfg["net"]["transitions"]["execute_failed"]
    orch = Orchestrator(cfg, executors={"worker": lambda t: 1 / 0})
    assert any("on_failure" in w for w in orch.verify().warnings)
    with pytest.raises(RunError, match="without on_failure"):
        orch.run("calcul")


def test_store_and_errors_on_retry():
    raw = load_yaml(TEMPLATE)
    raw["net"]["transitions"]["run_llm"]["store"] = "reponse"
    seen = []

    def llm(task):
        seen.append(task.errors)
        if not task.errors:
            raise ExecutionError("format")
        return "B"

    result = Orchestrator(raw, executors={"llm": llm}).run("Compare A et B.")
    assert result.data["reponse"] == "B"
    assert seen == [(), ("run_llm: ExecutionError: format",)]


def test_not_enabled_route_falls_back():
    raw = load_yaml(TEMPLATE)
    raw["net"]["initial"]["budget_llm"] = 0
    raw["net"]["max_calls"] = 0
    result = Orchestrator(raw).run("Compare A et B et recommande.")
    assert result.path[0] == "route_human"
    assert result.decisions[0].reason == "confident+not_enabled"


def test_detectors_can_be_replaced():
    orch = Orchestrator(TEMPLATE, detectors={"pii": lambda text: True})
    decision = orch.decide("Compare A et B")
    assert decision.label == "humain" and decision.flags == ("pii",)


def test_router_overrides():
    router = FixedRouter(
        {"express": 0.0, "complet": 0.0, "atypique": 1.0, "indemniser": 1.0, "enquete": 0.0}
    )
    # Labels of another point: contract violated at the first call. Since 0.4.0 (I5 c), the run
    # no longer stops: the decision goes to the fallback, with the error recorded.
    with pytest.raises(ContractViolation, match=r"unknown \['enquete', 'indemniser'\]"):
        Orchestrator(CLAIMS, router=router).decide("x")
    violated = Orchestrator(CLAIMS, router=router).run("x", data={"montant": 1})
    assert violated.decisions[0].reason == "router_error"
    assert violated.path[0] == "route_atypique"  # fallback of the "tri" point
    assert any("ContractViolation" in e for e in violated.errors)
    tri = FixedRouter({"express": 1.0, "complet": 0.0, "atypique": 0.0})
    result = Orchestrator(CLAIMS, router={"tri": tri}).run("n'importe quoi", data={"montant": 1})
    assert result.path[0] == "route_express" and tri.calls == ["n'importe quoi"]
    with pytest.raises(ConfigError, match="unknown"):
        Orchestrator(CLAIMS, router={"nope": tri})
    with pytest.raises(ConfigError, match="probabilities"):
        Orchestrator(CLAIMS, router={"tri": object()})


def test_second_point_reads_a_field():
    raw = load_yaml(CLAIMS)
    raw["net"]["transitions"]["synthesize"]["store"] = "autre"
    with pytest.raises(MalformedInput, match="non-text input"):
        Orchestrator(load_config(raw, base_dir=CLAIMS_DIR)).run(
            "Dégât des eaux.", data={"montant": 1}
        )
    raw["routing"][1]["error"] = "route_investigate"
    result = Orchestrator(load_config(raw, base_dir=CLAIMS_DIR)).run(
        "Dégât des eaux.", data={"montant": 1}
    )
    assert "route_investigate" in result.path
    assert result.decisions[1].reason == "malformed"


def test_hooks(tmp_path):
    cfg = base_config()
    cfg["net"]["transitions"]["go"]["hook"] = "normalize_whitespace"
    assert run_base(lambda t: t.text, cfg).output == "calcul du total"

    tagged = []
    cfg["net"]["transitions"]["go"]["hook"] = "tag"
    Orchestrator(cfg, hooks={"tag": lambda task: tagged.append(task.run_id)}).run("calcul")
    assert len(tagged) == 1

    (tmp_path / "hookmod.py").write_text("def mark(task):\n    task.data['hooked'] = True\n")
    cfg["net"]["transitions"]["go"]["hook"] = "hookmod:mark"
    try:
        assert (
            Orchestrator(load_config(cfg, base_dir=tmp_path)).run("calcul").data["hooked"] is True
        )
    finally:  # unloaded: the test can run again in the same process (T-HOOKS)
        sys.modules.pop("hookmod", None)

    cfg["net"]["transitions"]["go"]["hook"] = "inconnu"
    with pytest.raises(ConfigError, match="unknown hook"):
        Orchestrator(cfg)


def test_run_many_preserves_order_and_can_return_exceptions():
    orch = Orchestrator(TEMPLATE)
    texts = ["Résume A.", "Compare A et B.", "Bonjour"]
    results = orch.run_many(texts, concurrency=3)
    assert [r.decisions[0].label for r in results] == ["simple", "complexe", None]
    dict_items = orch.run_many([{"text": "Résume A.", "data": {"k": 1}, "run_id": "fixed-id"}])
    assert dict_items[0].run_id == "fixed-id" and dict_items[0].data["k"] == 1

    cfg = base_config()
    del cfg["net"]["transitions"]["execute"]["on_failure"]
    del cfg["net"]["transitions"]["execute_failed"]
    failing = Orchestrator(cfg, executors={"worker": lambda t: 1 / 0})
    mixed = failing.run_many(["calcul", "une plainte"], return_exceptions=True)
    assert isinstance(mixed[0], RunError) and mixed[1].final_state == "done"
    with pytest.raises(RunError, match="failure without on_failure"):
        failing.run_many(["calcul"])


def test_unverified_networks_are_refused_and_guarded():
    with pytest.raises(VerificationError, match="non_termination") as info:
        Orchestrator(cycle_config())
    assert not info.value.report.ok
    with pytest.raises(RunError, match="max_fires"):
        Orchestrator(cycle_config(), require_verified=False).run("x")

    raw = load_yaml(CLAIMS)
    del raw["net"]["transitions"]["degraded_both"]

    def boom(task):
        raise ExecutionError("panne")

    orch = Orchestrator(
        load_config(raw, base_dir=CLAIMS_DIR),
        executors={"fraud_score": boom, "coverage": boom},
        require_verified=False,
    )
    with pytest.raises(RunError, match="stuck"):
        orch.run("Incendie.", data={"montant": 1})


def test_input_type_and_clock():
    orch = Orchestrator(TEMPLATE, clock=lambda: 42.0)
    with pytest.raises(TypeError, match="text must be a string"):
        orch.run(123)
