"""0.4.1, correctif 3 : « tout interdit » se distingue de « incertain » en mode conforme.

En 0.4.0, en mode tau, un message dont toutes les routes sont interdites par une
contrainte active sortait avec la raison ``all_forbidden`` ; en mode conforme, il
sortait avec ``conformal_empty`` (ensemble prédit vide), comme un message sur lequel le
routeur hésite. L'audit et le résultat ne permettaient donc pas de distinguer un repli
**imposé par une règle** (donnée personnelle…) d'un repli **par incertitude**.
"""

from __future__ import annotations

import pytest

from helpers import TEMPLATE, FixedRouter, load_yaml
from petri_decide import ConformalCalibration, MemoryAuditSink, Orchestrator, fit_conformal
from petri_decide.routing import Constraint
from petri_decide.routing.gate import (
    ALL_FORBIDDEN,
    CONFORMAL_EMPTY,
    CONFORMAL_SINGLETON,
)
from test_constraints_safety import NAMES, make_gate

CONFIDENT = {"a": 0.9, "b": 0.05, "h": 0.05}


def calibration(q=0.3, counts=50):
    return ConformalCalibration(
        alpha=0.1,
        mode="mondrian",
        labels=NAMES,
        qhat=dict.fromkeys(NAMES, q),
        counts=dict.fromkeys(NAMES, counts),
    )


EVERYTHING = (Constraint("pii", NAMES),)


def test_all_forbidden_reason_in_conformal_mode():
    d = make_gate(CONFIDENT, EVERYTHING, conformal=calibration()).decide("PII")
    assert (d.transition, d.label, d.reason) == ("fb", None, ALL_FORBIDDEN)
    assert d.flags == ("pii",)
    assert d.prediction_set == ()  # mode conforme : ensemble (vide) toujours renseigné


def test_all_forbidden_by_several_constraints():
    constraints = (Constraint("pii", ("a", "b")), Constraint("f2", ("h",)))
    d = make_gate(CONFIDENT, constraints, conformal=calibration()).decide("PII F2")
    assert (d.transition, d.reason) == ("fb", ALL_FORBIDDEN)
    # Un seul drapeau : « h » reste autorisé ; le routeur n'y croit pas → incertain.
    partial = make_gate(CONFIDENT, constraints, conformal=calibration()).decide("PII")
    assert (partial.transition, partial.reason) == ("fb", CONFORMAL_EMPTY)


def test_all_forbidden_takes_precedence_over_undercalibration():
    """Même sans calibration utilisable, la cause du repli est la règle, pas le seuil."""
    undercalibrated = calibration(q=1.0, counts=2)
    assert undercalibrated.undercalibrated == frozenset(NAMES)
    d = make_gate(CONFIDENT, EVERYTHING, conformal=undercalibrated).decide("PII")
    assert (d.transition, d.reason) == ("fb", ALL_FORBIDDEN)


def test_uncertain_and_allowed_cases_are_unchanged():
    gate = make_gate({"a": 0.5, "b": 0.4, "h": 0.1}, EVERYTHING, conformal=calibration())
    assert gate.decide("rien").reason == CONFORMAL_EMPTY
    routed = make_gate(CONFIDENT, EVERYTHING, conformal=calibration()).decide("rien")
    assert (routed.transition, routed.reason) == ("ta", CONFORMAL_SINGLETON)


def test_tau_mode_is_unchanged():
    d = make_gate(CONFIDENT, EVERYTHING).decide("PII")
    assert (d.transition, d.reason, d.prediction_set) == ("fb", ALL_FORBIDDEN, None)


@pytest.mark.parametrize("conformal", [False, True])
def test_audit_and_result_say_all_forbidden(tmp_path, conformal):
    """Bout en bout, workflow de référence : texte avec e-mail, toutes les routes interdites."""
    raw = load_yaml(TEMPLATE)
    raw["routing"]["constraints"] = [{"when": "pii", "forbid": ["simple", "complexe", "humain"]}]
    if conformal:
        path = tmp_path / "tri.json"
        samples = [({"simple": 0.9, "complexe": 0.05, "humain": 0.05}, "simple")] * 30
        samples += [({"simple": 0.05, "complexe": 0.9, "humain": 0.05}, "complexe")] * 30
        samples += [({"simple": 0.05, "complexe": 0.05, "humain": 0.9}, "humain")] * 30
        fit_conformal(samples, ("simple", "complexe", "humain"), point="tri").save(path)
        raw["routing"]["conformal"] = str(path)
    sink = MemoryAuditSink()
    orchestrator = Orchestrator(
        raw,
        router=FixedRouter({"simple": 0.9, "complexe": 0.05, "humain": 0.05}),
        audit=sink,
        executors={"llm": lambda task: "ok", "agent": lambda task: "ok"},
        human=lambda review: True,
    )
    result = orchestrator.run("Résume ce texte et écris à jean@exemple.fr")
    assert result.decisions[0].reason == ALL_FORBIDDEN
    assert result.to_dict()["decisions"][0]["reason"] == ALL_FORBIDDEN
    decisions = [e.to_dict() for e in sink.events if e.kind == "decision"]
    assert [e["reason"] for e in decisions] == [ALL_FORBIDDEN]
    assert decisions[0]["transition"] == raw["routing"]["fallback"]
    assert decisions[0]["flags"] == ["pii"]
