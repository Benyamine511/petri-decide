"""Porte de décision : validation, contrat, contraintes, seuils, conformal."""

import pytest

from helpers import FixedRouter
from petri_decide import ConfigError, ConformalCalibration, ContractViolation, MalformedInput
from petri_decide.routing import (
    BUILTIN_DETECTORS,
    Constraint,
    DecisionGate,
    DecisionPoint,
    LabelSpec,
    detect_pii,
)
from petri_decide.routing.gate import (
    BELOW_TAU,
    CONFIDENT,
    CONFORMAL_AMBIGUOUS,
    CONFORMAL_EMPTY,
    CONFORMAL_SINGLETON,
    MALFORMED,
)

LABELS = (LabelSpec("a", "ta"), LabelSpec("b", "tb"), LabelSpec("h", "th"))


def point(**kw):
    defaults = {
        "name": "p",
        "source": "s",
        "labels": LABELS,
        "fallback": "fb",
        "error": "err",
        "tau": 0.6,
    }
    return DecisionPoint(**{**defaults, **kw})


def gate(probabilities=None, fn=None, **kw):
    return DecisionGate(point(**kw), FixedRouter(probabilities, fn), BUILTIN_DETECTORS)


def test_confident_decision():
    d = gate({"a": 0.8, "b": 0.1, "h": 0.1}).decide("texte")
    assert (d.transition, d.label, d.reason, d.score) == ("ta", "a", CONFIDENT, 0.8)


def test_below_tau_goes_to_fallback():
    d = gate({"a": 0.5, "b": 0.3, "h": 0.2}).decide("texte")
    assert (d.transition, d.label, d.reason) == ("fb", None, BELOW_TAU)


def test_label_specific_tau():
    strict = (LabelSpec("a", "ta", tau=0.9), LabelSpec("b", "tb"), LabelSpec("h", "th", tau=0.35))
    assert gate({"a": 0.8, "b": 0.1, "h": 0.1}, labels=strict).decide("x").transition == "fb"
    assert gate({"a": 0.3, "b": 0.3, "h": 0.4}, labels=strict).decide("x").transition == "th"


def test_ties_follow_declaration_order():
    assert gate({"a": 0.45, "b": 0.45, "h": 0.1}, tau=0.4).decide("x").label == "a"


@pytest.mark.parametrize("text", ["", "   ", "a\x00b", 123, None, "x" * 30])
def test_malformed_inputs_go_to_error_without_calling_the_router(text):
    g = gate({"a": 1.0, "b": 0.0, "h": 0.0}, max_chars=20)
    d = g.decide(text)
    assert (d.transition, d.reason) == ("err", MALFORMED)
    assert g.router.calls == []


def test_whitespace_corruption_is_opt_in():
    assert (
        gate({"a": 1, "b": 0, "h": 0}, whitespace_is_corruption=True).decide("a    b").reason
        == MALFORMED
    )
    assert gate({"a": 1, "b": 0, "h": 0}).decide("a    b").reason == CONFIDENT


def test_malformed_without_error_transition_raises():
    with pytest.raises(MalformedInput):
        gate({"a": 1, "b": 0, "h": 0}, error=None).decide("")


@pytest.mark.parametrize(
    "probabilities",
    [
        {"a": 0.5, "b": 0.5},
        {"a": 0.5, "b": 0.2, "h": 0.1, "z": 0.1},
        {"a": 0.9, "b": 0.2, "h": 0.0},
        {"a": float("nan"), "b": 0.0, "h": 0.0},
        {"a": -0.1, "b": 0.0, "h": 0.0},
        {"a": True, "b": 0.0, "h": 0.0},
        {"a": "0.5", "b": 0.0, "h": 0.0},
    ],
)
def test_router_contract_is_enforced(probabilities):
    with pytest.raises(ContractViolation):
        gate(probabilities).decide("texte")


def test_router_must_return_a_mapping():
    with pytest.raises(ContractViolation, match="mapping"):
        gate(fn=lambda text: [0.5, 0.5]).decide("texte")


def test_constraint_redirects_forbidden_mass():
    g = gate({"a": 0.7, "b": 0.1, "h": 0.2}, constraints=(Constraint("pii", ("a",), "h"),))
    d = g.decide("Écrivez à jean.dupont@exemple.fr")
    assert (d.transition, d.flags) == ("th", ("pii",))
    assert d.probabilities["a"] == 0.0
    assert d.probabilities["h"] == pytest.approx(0.9)


def test_constraint_without_redirect_removes_mass():
    g = gate({"a": 0.9, "b": 0.05, "h": 0.05}, constraints=(Constraint("pii", ("a",)),))
    d = g.decide("appelez le 06 12 34 56 78")
    assert d.transition == "fb"
    assert d.probabilities["a"] == 0.0


def test_constraint_inactive_without_flag():
    g = gate({"a": 0.9, "b": 0.05, "h": 0.05}, constraints=(Constraint("pii", ("a",), "h"),))
    assert g.decide("aucune donnée personnelle").transition == "ta"


def test_unknown_detector_is_rejected():
    with pytest.raises(ConfigError, match="détecteur"):
        DecisionGate(point(detectors=("nope",)), FixedRouter({}), BUILTIN_DETECTORS)


def test_decision_never_contains_the_text():
    d = gate({"a": 0.8, "b": 0.1, "h": 0.1}).decide("CONFIDENTIEL-123")
    assert d.content_hash.startswith("sha256:")
    assert "CONFIDENTIEL" not in str(d.to_dict())


def _calibration(q):
    return ConformalCalibration(
        alpha=0.1,
        mode="mondrian",
        labels=("a", "b", "h"),
        qhat={"a": q, "b": q, "h": q},
        counts={"a": 50, "b": 50, "h": 50},
    )


def test_conformal_singleton_routes_automatically():
    d = gate({"a": 0.8, "b": 0.1, "h": 0.1}, conformal=_calibration(0.3)).decide("x")
    assert (d.transition, d.reason, d.prediction_set) == ("ta", CONFORMAL_SINGLETON, ("a",))


def test_conformal_empty_or_ambiguous_goes_to_fallback():
    empty = gate({"a": 0.5, "b": 0.4, "h": 0.1}, conformal=_calibration(0.3)).decide("x")
    assert (empty.transition, empty.reason) == ("fb", CONFORMAL_EMPTY)
    ambiguous = gate({"a": 0.5, "b": 0.45, "h": 0.05}, conformal=_calibration(0.6)).decide("x")
    assert (ambiguous.transition, ambiguous.reason) == ("fb", CONFORMAL_AMBIGUOUS)
    assert ambiguous.prediction_set == ("a", "b")


@pytest.mark.parametrize(
    "text",
    [
        "jean.dupont@exemple.fr",
        "+33 6 12 34 56 78",
        "06 12 34 56 78",
        "FR76 3000 6000 0112 3456 7890 189",
        "carte 4111 1111 1111 1111",
    ],
)
def test_pii_detector_positives(text):
    assert detect_pii(text)


@pytest.mark.parametrize(
    "text", ["Commande 12345", "Le 12/03/2024", "carte 4111 1111 1111 1112", "Bonjour"]
)
def test_pii_detector_negatives(text):
    assert not detect_pii(text)
