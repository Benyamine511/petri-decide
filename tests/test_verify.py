"""Formal proof: proven properties, violations and witness paths."""

import pytest

from helpers import CLAIMS, CLAIMS_DIR, TEMPLATE, cycle_config, load_yaml
from petri_decide import Orchestrator, load_config, verify_net
from petri_decide.verify import BUDGET, DEADLOCK, MAX_CALLS, MAX_FIRES, NON_TERMINATION, STATE_LIMIT


def test_reference_workflow_is_proven():
    report = verify_net(load_config(TEMPLATE).net)
    assert report.ok
    assert report.max_fires_bound == 5  # 0.7.0: giving up ends on failed, no review
    assert report.max_calls_bound == 2
    assert set(report.final_states) == {"deployed", "rejected", "failed", "pending_review"}
    assert "OK" in report.summary()


def test_claims_example_is_proven():
    report = verify_net(load_config(CLAIMS).net)
    assert report.ok, report.summary()
    assert report.max_calls_bound == 1


def test_fan_in_without_degraded_branch_is_a_deadlock_with_witness():
    raw = load_yaml(CLAIMS)
    del raw["net"]["transitions"]["degraded_both"]
    report = verify_net(load_config(raw, base_dir=CLAIMS_DIR).net)
    assert not report.ok
    deadlock = next(v for v in report.violations if v.kind == DEADLOCK)
    assert deadlock.witness[0] == "route_complet"
    assert {"fraud_error", "coverage_error"} <= set(deadlock.witness)
    assert "fraud_failed" in deadlock.message


def test_infinite_loop_is_reported():
    report = verify_net(load_config(cycle_config()).net)
    violation = next(v for v in report.violations if v.kind == NON_TERMINATION)
    assert {"ab", "ba"} <= set(violation.witness)
    assert violation.message == "a cycle allows an infinite run"  # library messages are in English
    assert report.max_fires_bound is None
    assert any("finish" in w for w in report.warnings)


def test_budget_must_be_conserved():
    raw = {
        "net": {
            "places": ["request", "pool", "used", "done"],
            "initial": {"request": 1, "pool": 1},
            "terminal": ["done"],
            "budgets": [{"pool": "pool", "used": "used"}],
            "transitions": {"spend": {"pre": {"request": 1, "pool": 1}, "post": {"done": 1}}},
        }
    }
    report = verify_net(load_config(raw).net)
    assert [v.kind for v in report.violations] == [BUDGET]


@pytest.mark.parametrize(
    ("key", "value", "kind"), [("max_fires", 3, MAX_FIRES), ("max_calls", 1, MAX_CALLS)]
)
def test_bounds_are_enforced(key, value, kind):
    raw = load_yaml(TEMPLATE)
    raw["net"][key] = value
    report = verify_net(load_config(raw).net)
    assert kind in [v.kind for v in report.violations]


def test_state_limit():
    report = verify_net(load_config(TEMPLATE).net, state_limit=2)
    assert not report.ok
    assert report.violations[0].kind == STATE_LIMIT


def test_warnings_for_dead_transitions_and_unreachable_terminals():
    raw = load_yaml(TEMPLATE)
    raw["net"]["places"] += ["never", "archived"]
    raw["net"]["terminal"].append("archived")
    raw["net"]["transitions"]["ghost"] = {"pre": {"never": 1}, "post": {"archived": 1}}
    report = verify_net(load_config(raw).net)
    assert report.ok
    assert "transition never fireable: ghost" in report.warnings
    assert "terminal place never reached: archived" in report.warnings


def test_smoke_examples_are_part_of_the_report():
    report = Orchestrator(TEMPLATE).verify()
    assert report.smoke_ok
    assert len(report.smoke) == 3
    data = report.to_dict()
    assert data["ok"] and data["smoke_ok"]

    raw = load_yaml(TEMPLATE)
    raw["routing"]["examples"] = [{"text": "Bonjour", "expect": "simple"}]
    failing = Orchestrator(raw).verify()
    assert failing.ok and not failing.smoke_ok
    assert "✗ [tri] expected simple, got fallback" in failing.summary()
