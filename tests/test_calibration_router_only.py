"""0.4.1, correctif 1 : la calibration mesure le routeur seul.

En 0.4.0, ``calibrate_conformal``, ``sweep_tau`` et ``evaluate_gate`` passaient par
``gate.score`` : détecteurs **et contraintes** appliqués. Un exemple de calibration
signalé (``pii``) dont le label vrai est interdit recevait une probabilité nulle, donc
un score de non-conformité de 1 ; dès que plus d'``alpha`` des exemples étaient
signalés, ``qhat`` valait 1,0 (seuil nul : tous les labels sous-calibrés, tout au
repli). Benchmark réel : 124 exemples signalés sur 280 avec un détecteur GLiNER-PII.

La garantie conforme porte sur le routeur (le label vrai est dans l'ensemble prédit) ;
les contraintes sont une règle déterministe appliquée **après**, en production. On
calibre donc sur les probabilités brutes du routeur (contrat vérifié, sans détecteur
ni contrainte).
"""

from __future__ import annotations

import json

import pytest

from helpers import FixedRouter
from petri_decide.routing import (
    Constraint,
    DecisionGate,
    DecisionPoint,
    LabeledSample,
    LabelSpec,
    calibrate_conformal,
    evaluate_gate,
    sweep_tau,
)
from test_cli import call

LABELS = (LabelSpec("a", "ta"), LabelSpec("b", "tb"))
# Le routeur est sûr de lui : p(label vrai) = 0,9 pour chaque exemple.
PROBABILITIES = {"a": {"a": 0.9, "b": 0.1}, "b": {"a": 0.1, "b": 0.9}}


def _router() -> FixedRouter:
    return FixedRouter(fn=lambda text: PROBABILITIES[text.split()[0]])


def _samples() -> list[LabeledSample]:
    # 40 exemples, dont la moitié contient « PII » (drapeau levé).
    return [
        LabeledSample(f"{label} exemple {i}{' PII' if i % 2 else ''}", label)
        for label in ("a", "b")
        for i in range(20)
    ]


ALL_FORBIDDEN_IF_PII = (Constraint("pii", ("a", "b")),)


def _gate(detectors=("pii",), constraints=ALL_FORBIDDEN_IF_PII, calls=None):
    point = DecisionPoint(
        name="p",
        source="s",
        labels=LABELS,
        fallback="fb",
        error="err",
        tau=0.5,
        detectors=detectors,
        constraints=tuple(constraints),
    )

    def detector(text: str) -> bool:
        if calls is not None:
            calls.append(text)
        return "PII" in text

    return DecisionGate(point, _router(), {"pii": detector})


def test_conformal_calibration_ignores_constraints():
    with_constraints = calibrate_conformal(_gate(), _samples(), alpha=0.1, mode="global")
    without = calibrate_conformal(_gate((), ()), _samples(), alpha=0.1, mode="global")
    # 0.4.0 : qhat = 1.0 (seuil nul, tous les labels sous-calibrés).
    assert with_constraints.qhat == without.qhat
    assert with_constraints.qhat["*"] == pytest.approx(0.1)
    assert with_constraints.undercalibrated == frozenset()


def test_mondrian_calibration_ignores_constraints():
    calibration = calibrate_conformal(_gate(), _samples(), alpha=0.1, mode="mondrian")
    assert calibration.qhat == {"a": pytest.approx(0.1), "b": pytest.approx(0.1)}
    assert calibration.undercalibrated == frozenset()


def test_calibration_does_not_run_detectors():
    """Le routeur seul : un détecteur coûteux (modèle NER) n'est pas appelé."""
    calls: list[str] = []
    calibrate_conformal(_gate(calls=calls), _samples(), alpha=0.1, mode="global")
    sweep_tau(_gate(calls=calls), _samples())
    assert calls == []


def test_sweep_tau_measures_the_router_alone():
    rows = sweep_tau(_gate(), _samples(), taus=(0.5, 0.95))
    reference = sweep_tau(_gate((), ()), _samples(), taus=(0.5, 0.95))
    assert rows == reference
    # 0.4.0 : la moitié des exemples (probabilités nulles) comptés comme repli.
    assert (rows[0].auto_rate, rows[0].accuracy) == (1.0, 1.0)
    assert rows[1].auto_rate == 0.0


def test_redirect_does_not_bias_the_sweep():
    """Une contrainte avec redirect déplaçait la masse vers un autre label : erreurs fictives."""
    redirected = _gate(constraints=(Constraint("pii", ("a",), "b"),))
    assert sweep_tau(redirected, _samples(), taus=(0.5,))[0].accuracy == 1.0


def test_evaluate_gate_measures_coverage_of_the_router():
    calibration = calibrate_conformal(_gate((), ()), _samples(), alpha=0.1, mode="global")
    report = evaluate_gate(_gate(), calibration, _samples())
    assert report.coverage == 1.0 and report.singleton_rate == 1.0


def test_decisions_still_apply_constraints():
    """La production n'est pas modifiée : un texte signalé ne part jamais vers un label interdit."""
    calibration = calibrate_conformal(_gate(), _samples(), alpha=0.1, mode="global")
    point = DecisionPoint(
        name="p",
        source="s",
        labels=LABELS,
        fallback="fb",
        error="err",
        detectors=("pii",),
        constraints=(Constraint("pii", ("a", "b")),),
        conformal=calibration,
    )
    gate = DecisionGate(point, _router(), {"pii": lambda text: "PII" in text})
    flagged = gate.decide("a exemple PII")
    assert (flagged.transition, flagged.label) == ("fb", None)
    clean = gate.decide("a exemple")
    assert (clean.transition, clean.label) == ("ta", "a")


def test_raw_probabilities_are_contract_checked():
    point = DecisionPoint(name="p", source="s", labels=LABELS, fallback="fb", detectors=())
    gate = DecisionGate(point, FixedRouter({"a": 0.9}), {})
    from petri_decide import ContractViolation

    with pytest.raises(ContractViolation):
        gate.raw_probabilities("x")


def test_cli_calibrate_with_pii_constraint_is_not_undercalibrated(tmp_path):
    """Bout en bout : le workflow de référence (pii interdit « complexe ») et des exemples
    « complexe » contenant une adresse e-mail."""
    from helpers import TEMPLATE

    lines = []
    for i in range(30):
        lines.append({"text": f"Résume ce texte numéro {i}.", "label": "simple"})
        lines.append(
            {
                "text": f"Compare les offres A et B en détail {i}, réponse à jean{i}@exemple.fr",
                "label": "complexe",
            }
        )
        lines.append({"text": f"Je veux parler à un conseiller {i}.", "label": "humain"})
    labeled = tmp_path / "l.jsonl"
    labeled.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    code, out, err = call(
        "calibrate",
        TEMPLATE,
        labeled,
        "--conformal",
        "--mode",
        "mondrian",
        "--out",
        tmp_path / "c.json",
        "--json",
    )
    assert code == 0, err
    payload = json.loads(out)
    # 0.4.0 : « complexe » (toujours signalé) avait un seuil nul.
    assert payload["labels"]["complexe"]["threshold"] > 0.0
    assert not any("complexe" in w for w in payload["warnings"])
