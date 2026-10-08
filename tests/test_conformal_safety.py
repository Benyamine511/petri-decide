"""C2 : prédiction conforme sûre par défaut.

En 0.3.0, en Mondrian, un label sous-échantillonné recevait un seuil nul : toujours
dans l'ensemble prédit ; si l'ensemble se réduisait à lui, il était routé automatiquement
(``conformal_singleton``), même interdit par une contrainte (texte avec IBAN envoyé au
LLM), alors que la documentation promettait « toujours inclus → repli ».
"""

from __future__ import annotations

import dataclasses
import json

import pytest

from helpers import TEMPLATE, FixedRouter, load_yaml
from petri_decide import ConformalCalibration, Orchestrator, fit_conformal, load_config
from petri_decide.routing import (
    BUILTIN_DETECTORS,
    Constraint,
    DecisionGate,
    DecisionPoint,
    LabelSpec,
)
from petri_decide.routing import conformal as conformal_module
from petri_decide.routing import gate as gate_module
from petri_decide.routing.conformal import evaluate_conformal
from petri_decide.routing.gate import (
    ALL_FORBIDDEN,
    CONFORMAL_AMBIGUOUS,
    CONFORMAL_SINGLETON,
)
from test_constraints_safety import (
    _CONSTRAINT_SETS,
    _GRID,
    DETECTORS,
    LABELS,
    NAMES,
    TEXTS,
    _check_never_forbidden,
    forbidden_by,
    make_gate,
)

# Valeur littérale (et non importée) : le module se charge aussi sur la version 0.3.0,
# ce qui permet de constater que ces tests y échouent un par un.
CONFORMAL_UNDERCALIBRATED = "conformal_undercalibrated"
TRI = ("simple", "complexe", "humain")
# Calibration du rapport (r02) : 'complexe' n'a que 2 exemples (< 9 pour alpha = 0,1).
R02_SAMPLES = (
    [({"simple": 0.95, "complexe": 0.03, "humain": 0.02}, "simple")] * 20
    + [({"simple": 0.02, "complexe": 0.03, "humain": 0.95}, "humain")] * 20
    + [({"simple": 0.1, "complexe": 0.8, "humain": 0.1}, "complexe")] * 2
)
IBAN = "Mon IBAN FR76 3000 6000 0112 3456 7890 189, que faire ?"
HESITANT = {"simple": 0.5, "complexe": 0.05, "humain": 0.45}


def r02_calibration():
    return fit_conformal(R02_SAMPLES, TRI, alpha=0.1, mode="mondrian", point="tri")


def tri_gate(probabilities, calibration, constraints=()):
    config = load_config(TEMPLATE)
    point = dataclasses.replace(
        config.points[0], conformal=calibration, constraints=tuple(constraints)
    )
    return DecisionGate(point, FixedRouter(probabilities), BUILTIN_DETECTORS)


def mondrian(qhat, counts, labels=NAMES, alpha=0.1):
    return ConformalCalibration(
        alpha=alpha, mode="mondrian", labels=labels, qhat=qhat, counts=counts
    )


# -- cas du rapport d'analyse (r02) ------------------------------------------------


def test_undercalibrated_label_is_flagged():
    calibration = r02_calibration()
    assert calibration.threshold("complexe") == pytest.approx(0.0)
    assert calibration.undercalibrated == frozenset({"complexe"})
    assert "fallback" in calibration.warnings[0]


def test_iban_with_undercalibrated_forbidden_label_goes_to_fallback():
    """r02 : IBAN, contrainte pii (complexe interdit → humain), complexe sous-calibré."""
    gate = tri_gate(HESITANT, r02_calibration(), [Constraint("pii", ("complexe",), "humain")])
    d = gate.decide(IBAN)
    assert d.flags == ("pii",)
    assert (d.transition, d.label) == ("route_human", None)
    assert d.reason == CONFORMAL_UNDERCALIBRATED
    assert d.prediction_set == ()  # 'complexe', interdit, est retiré de l'ensemble


def test_undercalibrated_singleton_without_constraint_goes_to_fallback():
    """Sans drapeau, l'ensemble réduit au label sous-calibré ne doit pas être routé."""
    d = tri_gate(HESITANT, r02_calibration()).decide("que faire de mon compte ?")
    assert (d.transition, d.label, d.reason) == ("route_human", None, CONFORMAL_UNDERCALIBRATED)
    assert d.prediction_set == ("complexe",)


def test_end_to_end_iban_never_reaches_the_llm(tmp_path):
    """Scénario r02 de bout en bout (configuration chargée normalement)."""
    path = tmp_path / "cal.json"
    r02_calibration().save(path)
    raw = load_yaml(TEMPLATE)
    raw["routing"]["conformal"] = str(path)
    seen: list[str] = []
    orch = Orchestrator(
        raw,
        router=FixedRouter(HESITANT),
        executors={"llm": lambda task: seen.append(task.text) or "ok"},
    )
    result = orch.run(IBAN)
    assert result.decisions[0].transition == "route_human"
    assert "route_llm" not in result.path and seen == []


def test_set_with_an_undercalibrated_label_is_never_routed():
    calibration = mondrian({"a": 0.5, "b": 1.0, "h": 0.5}, {"a": 50, "b": 3, "h": 50})
    ambiguous = make_gate({"a": 0.6, "b": 0.3, "h": 0.1}, (), conformal=calibration).decide("x")
    assert (ambiguous.transition, ambiguous.reason) == ("fb", CONFORMAL_UNDERCALIBRATED)
    assert ambiguous.prediction_set == ("a", "b")


def test_forbidden_undercalibrated_label_still_sends_to_fallback():
    """Le label sous-calibré est retiré de l'ensemble s'il est interdit, mais sa présence
    (seuil nul, toujours inclus) envoie quand même au repli : vérifié avant le retrait."""
    calibration = mondrian({"a": 0.5, "b": 1.0, "h": 0.5}, {"a": 50, "b": 2, "h": 50})
    constraints = (Constraint("pii", ("b",)),)
    probabilities = {"a": 0.7, "b": 0.2, "h": 0.1}
    d = make_gate(probabilities, constraints, conformal=calibration).decide("PII")
    assert (d.transition, d.label, d.reason) == ("fb", None, CONFORMAL_UNDERCALIBRATED)
    assert d.prediction_set == ("a",)
    same = make_gate(probabilities, constraints, conformal=calibration).decide("rien")
    assert (same.transition, same.reason, same.prediction_set) == (
        "fb",
        CONFORMAL_UNDERCALIBRATED,
        ("a", "b"),
    )


class _LeakyCalibration(ConformalCalibration):
    """Calibration défectueuse : l'ensemble prédit contient tous les labels, même à p = 0."""

    def prediction_set(self, probabilities):
        return self.labels


def test_forbidden_labels_are_removed_from_the_prediction_set():
    """Défense en profondeur : un label interdit qui entrerait dans l'ensemble en sort."""
    leaky = _LeakyCalibration(
        alpha=0.1,
        mode="mondrian",
        labels=NAMES,
        qhat={"a": 0.5, "b": 0.5, "h": 0.5},
        counts={"a": 50, "b": 50, "h": 50},
    )
    constraints = (Constraint("pii", ("a", "b")),)
    gate = make_gate({"a": 0.6, "b": 0.3, "h": 0.1}, constraints, conformal=leaky)
    d = gate.decide("PII")
    assert (d.transition, d.label, d.reason, d.prediction_set) == (
        "th",
        "h",
        CONFORMAL_SINGLETON,
        ("h",),
    )
    assert gate.decide("rien").reason == CONFORMAL_AMBIGUOUS
    everything = make_gate(
        {"a": 0.6, "b": 0.3, "h": 0.1}, (Constraint("pii", NAMES),), conformal=leaky
    )
    # 0.4.1 : tous les labels interdits → raison all_forbidden (0.4.0 : conformal_empty) ;
    # le repli et l'ensemble prédit vide sont inchangés.
    assert (
        everything.decide("PII").transition,
        everything.decide("PII").reason,
        everything.decide("PII").prediction_set,
    ) == ("fb", ALL_FORBIDDEN, ())


def test_global_mode_with_too_few_examples_never_routes():
    """Mode global, un seul label et trop peu d'exemples : avant, routage automatique."""
    calibration = fit_conformal([({"a": 0.9}, "a")] * 3, ("a",), alpha=0.1, mode="global")
    assert calibration.undercalibrated == frozenset({"a"})
    d = make_gate({"a": 0.9}, (), labels=(LabelSpec("a", "ta"),), conformal=calibration).decide("x")
    assert (d.transition, d.reason) == ("fb", CONFORMAL_UNDERCALIBRATED)


# -- critère « sous-calibré » et compatibilité du format ------------------------------


def test_reason_constant():
    assert gate_module.CONFORMAL_UNDERCALIBRATED == CONFORMAL_UNDERCALIBRATED


def test_minimum_calibration_size():
    minimum_calibration_size = conformal_module.minimum_calibration_size
    assert minimum_calibration_size(0.1) == 9
    assert minimum_calibration_size(0.05) == 19
    assert minimum_calibration_size(0.2) == 4
    with pytest.raises(ValueError):
        minimum_calibration_size(0.0)


def test_undercalibrated_uses_counts_when_present_and_threshold_otherwise():
    # Fichier modifié à la main : seuil non nul mais trop peu d'exemples.
    edited = mondrian({"a": 0.5, "b": 0.5, "h": 0.5}, {"a": 50, "b": 3, "h": 50})
    assert edited.undercalibrated == frozenset({"b"})
    # Compteur absent pour un label alors que d'autres sont présents : 0 exemple.
    partial = mondrian({"a": 0.5, "b": 0.5, "h": 0.5}, {"a": 50, "b": 50})
    assert partial.undercalibrated == frozenset({"h"})
    # Sans aucun compteur (fichier ancien ou écrit à la main) : seul le seuil nul compte.
    no_counts = mondrian({"a": 0.5, "b": 1.0, "h": 0.5}, {})
    assert no_counts.undercalibrated == frozenset({"b"})
    # Mode global : décision pour tous les labels à la fois.
    ok = ConformalCalibration(0.1, "global", NAMES, {"*": 0.5}, {"a": 5, "b": 5, "h": 5})
    few = ConformalCalibration(0.1, "global", NAMES, {"*": 0.5}, {"a": 2, "b": 2, "h": 2})
    assert ok.undercalibrated == frozenset() and few.undercalibrated == frozenset(NAMES)


def test_calibration_format_is_unchanged(tmp_path):
    """Un fichier 0.3.0 (même clés, même format) se relit et se réécrit à l'identique."""
    data = {
        "format": "petri-decide/conformal@1",
        "alpha": 0.1,
        "mode": "mondrian",
        "point": "tri",
        "labels": ["simple", "complexe", "humain"],
        "qhat": {"simple": 0.05, "complexe": 1.0, "humain": 0.05},
        "counts": {"simple": 20, "complexe": 2, "humain": 20},
        "warnings": ["label 'complexe' : 2 exemple(s) < 9, il sera toujours inclus"],
    }
    path = tmp_path / "old.json"
    path.write_text(json.dumps(data))
    calibration = ConformalCalibration.load(path)
    assert calibration.to_dict() == data
    assert calibration.undercalibrated == frozenset({"complexe"})


def test_invalid_alpha_is_rejected():
    with pytest.raises(ValueError, match="alpha"):
        mondrian({"a": 0.5, "b": 0.5, "h": 0.5}, {}, alpha=1.5)


def test_evaluation_does_not_count_undercalibrated_singletons_as_automatic():
    calibration = r02_calibration()
    report = evaluate_conformal(calibration, [(HESITANT, "complexe")])
    assert report.singleton_rate == 0.0 and report.coverage == 1.0


# -- propriété : grille exhaustive ---------------------------------------------------

_CALIBRATIONS = {
    "calibrée": mondrian({"a": 0.5, "b": 0.5, "h": 0.5}, {"a": 50, "b": 50, "h": 50}),
    "a sous-calibré": mondrian({"a": 1.0, "b": 0.5, "h": 0.5}, {"a": 2, "b": 50, "h": 50}),
    "h sous-calibré": mondrian({"a": 0.4, "b": 0.6, "h": 1.0}, {"a": 50, "b": 50, "h": 0}),
    "tout inclus": mondrian({"a": 1.0, "b": 1.0, "h": 1.0}, {"a": 1, "b": 1, "h": 1}),
    "global": ConformalCalibration(0.1, "global", NAMES, {"*": 0.6}, {"a": 9, "b": 9, "h": 9}),
}
# Oracle indépendant du code testé : labels sans garantie (trop peu d'exemples, seuil nul).
_UNDERCALIBRATED = {
    "calibrée": set(),
    "a sous-calibré": {"a"},
    "h sous-calibré": {"h"},
    "tout inclus": set(NAMES),
    "global": set(),
}


@pytest.mark.parametrize("name", list(_CALIBRATIONS))
def test_property_forbidden_label_is_never_the_route_with_conformal(name):
    """Pour toute combinaison, aucun label interdit n'est choisi en mode conforme."""
    _check_never_forbidden(0.6, conformal=_CALIBRATIONS[name])


@pytest.mark.parametrize("name", list(_CALIBRATIONS))
def test_property_undercalibrated_label_is_never_routed(name):
    """Une route automatique n'a jamais lieu sur un ensemble avec un label sous-calibré,
    et seulement sur un singleton d'un label autorisé."""
    calibration = _CALIBRATIONS[name]
    undercalibrated = _UNDERCALIBRATED[name]
    for constraints in _CONSTRAINT_SETS:
        for probabilities in _GRID:
            point = DecisionPoint(
                name="p",
                source="s",
                labels=LABELS,
                fallback="fb",
                detectors=("pii", "f2"),
                constraints=constraints,
                conformal=calibration,
            )
            gate = DecisionGate(point, FixedRouter(probabilities), DETECTORS)
            for flags, text in TEXTS.items():
                d = gate.decide(text)
                context = (name, constraints, probabilities, flags, d)
                assert d.prediction_set is not None, context
                assert not set(d.prediction_set) & forbidden_by(constraints, flags), context
                if d.label is not None:
                    assert d.reason == CONFORMAL_SINGLETON, context
                    assert d.prediction_set == (d.label,), context
                    assert d.label not in undercalibrated, context
