"""0.4.1, fix 1: calibration measures the router alone.

In 0.4.0, ``calibrate_conformal``, ``sweep_tau`` and ``evaluate_gate`` went through
``gate.score``: detectors **and constraints** applied. A flagged calibration example
(``pii``) whose true label is forbidden got a zero probability, hence a non-conformity
score of 1; as soon as more than ``alpha`` of the examples were flagged, ``qhat`` was 1.0
(zero threshold: every label under-calibrated, everything to the fallback). Real
benchmark: 124 flagged examples out of 280 with a GLiNER-PII detector.

The conformal guarantee is about the router (the true label is in the predicted set);
constraints are a deterministic rule applied **afterwards**, in production. So we
calibrate on the raw router probabilities (contract checked, without detectors or
constraints).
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
# The router is confident: p(true label) = 0.9 for each example.
PROBABILITIES = {"a": {"a": 0.9, "b": 0.1}, "b": {"a": 0.1, "b": 0.9}}


def _router() -> FixedRouter:
    return FixedRouter(fn=lambda text: PROBABILITIES[text.split()[0]])


def _samples() -> list[LabeledSample]:
    # 40 examples, half of which contain "PII" (flag raised).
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
    # 0.4.0: qhat = 1.0 (zero threshold, every label under-calibrated).
    assert with_constraints.qhat == without.qhat
    assert with_constraints.qhat["*"] == pytest.approx(0.1)
    assert with_constraints.undercalibrated == frozenset()


def test_mondrian_calibration_ignores_constraints():
    calibration = calibrate_conformal(_gate(), _samples(), alpha=0.1, mode="mondrian")
    assert calibration.qhat == {"a": pytest.approx(0.1), "b": pytest.approx(0.1)}
    assert calibration.undercalibrated == frozenset()


def test_calibration_does_not_run_detectors():
    """The router alone: a costly detector (NER model) is not called."""
    calls: list[str] = []
    calibrate_conformal(_gate(calls=calls), _samples(), alpha=0.1, mode="global")
    sweep_tau(_gate(calls=calls), _samples())
    assert calls == []


def test_sweep_tau_measures_the_router_alone():
    rows = sweep_tau(_gate(), _samples(), taus=(0.5, 0.95))
    reference = sweep_tau(_gate((), ()), _samples(), taus=(0.5, 0.95))
    assert repr(rows) == repr(reference)  # repr: nan (nothing routed) != nan
    # 0.4.0: half of the examples (zero probabilities) counted as fallback.
    assert (rows[0].auto_rate, rows[0].accuracy) == (1.0, 1.0)
    assert rows[1].auto_rate == 0.0


def test_redirect_does_not_bias_the_sweep():
    """A constraint with redirect moved the mass to another label: fictitious errors."""
    redirected = _gate(constraints=(Constraint("pii", ("a",), "b"),))
    assert sweep_tau(redirected, _samples(), taus=(0.5,))[0].accuracy == 1.0


def test_evaluate_gate_measures_coverage_of_the_router():
    calibration = calibrate_conformal(_gate((), ()), _samples(), alpha=0.1, mode="global")
    report = evaluate_gate(_gate(), calibration, _samples())
    assert report.coverage == 1.0 and report.singleton_rate == 1.0


def test_decisions_still_apply_constraints():
    """Production is not modified: a flagged text never goes to a forbidden label."""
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

    with pytest.raises(ContractViolation, match=r"missing labels \['b'\]"):
        gate.raw_probabilities("x")


def test_cli_calibrate_with_pii_constraint_is_not_undercalibrated(tmp_path):
    """End to end: the reference workflow (pii forbids "complexe") and "complexe"
    examples containing an e-mail address."""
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
    # 0.4.0: "complexe" (always flagged) had a zero threshold.
    assert payload["labels"]["complexe"]["threshold"] > 0.0
    assert not any("complexe" in w for w in payload["warnings"])
