"""Conformal prediction: quantile, coverage guarantee, integration with the gate."""

import json
import math
import random

import pytest

from helpers import EXAMPLES, TEMPLATE, load_yaml
from petri_decide import (
    ConfigError,
    ConformalCalibration,
    Orchestrator,
    evaluate_conformal,
    fit_conformal,
)
from petri_decide.routing import (
    calibrate_conformal,
    conformal_quantile,
    evaluate_gate,
    load_labeled,
    sweep_tau,
)
from petri_decide.routing.gate import CONFORMAL_AMBIGUOUS, CONFORMAL_EMPTY, CONFORMAL_SINGLETON

LABELS = ("a", "b", "c")


def test_quantile_exact_values():
    scores = [0.1 * i for i in range(1, 10)]
    assert conformal_quantile(scores, 0.1) == pytest.approx(0.9)
    assert conformal_quantile(scores, 0.5) == pytest.approx(0.5)
    assert conformal_quantile([0.2, 0.4, 0.6], 0.1) == 1.0
    assert conformal_quantile([], 0.1) == 1.0
    with pytest.raises(ValueError, match="alpha must be in"):
        conformal_quantile(scores, 0.0)


def _synthetic(n, rng):
    samples = []
    for _ in range(n):
        truth = rng.choice(LABELS)
        logits = {label: rng.gauss(0, 1) + (1.2 if label == truth else 0.0) for label in LABELS}
        top = max(logits.values())
        exps = {k: math.exp(v - top) for k, v in logits.items()}
        total = sum(exps.values())
        samples.append(({k: v / total for k, v in exps.items()}, truth))
    return samples


@pytest.mark.parametrize("mode", ["global", "mondrian"])
@pytest.mark.parametrize("alpha", [0.1, 0.2])
def test_coverage_guarantee_holds(mode, alpha):
    rng = random.Random(1234)
    calibration = fit_conformal(_synthetic(3000, rng), LABELS, alpha=alpha, mode=mode)
    test = _synthetic(6000, rng)
    report = evaluate_conformal(calibration, test)
    assert report.coverage >= 1 - alpha - 0.015
    assert 0.0 < report.singleton_rate < 1.0
    if mode == "mondrian":
        for label in LABELS:
            subset = [s for s in test if s[1] == label]
            assert evaluate_conformal(calibration, subset).coverage >= 1 - alpha - 0.03


def test_insufficient_data_is_safe_and_warned():
    calibration = fit_conformal([({"a": 0.9, "b": 0.05, "c": 0.05}, "a")] * 3, LABELS, alpha=0.1)
    assert calibration.warnings
    assert calibration.qhat["a"] == 1.0
    assert set(calibration.prediction_set({"a": 0.99, "b": 0.0, "c": 0.01})) >= {"a", "b", "c"} - {
        "x"
    }
    global_cal = fit_conformal([({"a": 0.9, "b": 0.05, "c": 0.05}, "a")] * 3, LABELS, mode="global")
    assert global_cal.warnings


def test_roundtrip_and_fingerprint(tmp_path):
    calibration = fit_conformal(_synthetic(200, random.Random(0)), LABELS, alpha=0.1, point="tri")
    path = tmp_path / "c.json"
    calibration.save(path)
    again = ConformalCalibration.load(path)
    assert again.to_dict() == calibration.to_dict()
    assert again.fingerprint == calibration.fingerprint
    other = fit_conformal(_synthetic(200, random.Random(0)), LABELS, alpha=0.2, point="tri")
    assert other.fingerprint != calibration.fingerprint


@pytest.mark.parametrize(
    "data",
    [
        {"format": "autre"},
        {"format": "petri-decide/conformal@1", "mode": "x", "labels": [], "qhat": {}, "alpha": 0.1},
        {
            "format": "petri-decide/conformal@1",
            "mode": "mondrian",
            "labels": ["a"],
            "qhat": {},
            "alpha": 0.1,
        },
    ],
)
def test_invalid_calibration_files(data):
    with pytest.raises(ValueError, match="unknown calibration format|unknown mode|qhat incomplete"):
        ConformalCalibration.from_dict(data)


def test_fit_and_evaluate_errors():
    with pytest.raises(ValueError, match="unknown"):
        fit_conformal([({"a": 1.0}, "zzz")], LABELS)
    with pytest.raises(ValueError, match="no calibration example"):
        fit_conformal([], LABELS)
    with pytest.raises(ValueError, match="no evaluation example"):
        evaluate_conformal(fit_conformal([({"a": 1.0}, "a")], LABELS), [])


def test_calibration_plugs_into_the_workflow(tmp_path):
    orch = Orchestrator(TEMPLATE)
    gate = orch.gates["tri"]
    calibration = calibrate_conformal(gate, load_labeled(EXAMPLES / "labeled.jsonl"), alpha=0.2)
    path = tmp_path / "tri.conformal.json"
    calibration.save(path)
    raw = load_yaml(TEMPLATE)
    raw["routing"]["conformal"] = str(path)
    calibrated = Orchestrator(raw)
    decision = calibrated.decide("Résume ce rapport.")
    assert decision.reason in {CONFORMAL_SINGLETON, CONFORMAL_EMPTY, CONFORMAL_AMBIGUOUS}
    assert decision.prediction_set is not None
    assert calibrated.provenance["conformal"]["tri"] == calibration.fingerprint
    assert calibrated.config.fingerprint != orch.config.fingerprint
    report = evaluate_gate(gate, calibration, load_labeled(EXAMPLES / "labeled_eval.jsonl"))
    assert report.n > 0 and 0.0 <= report.coverage <= 1.0


def test_calibration_must_match_the_point(tmp_path):
    wrong_labels = fit_conformal([({"x": 1.0}, "x")], ("x", "y"))
    other_point = fit_conformal(
        [({"simple": 1.0}, "simple")], ("simple", "complexe", "humain"), point="autre"
    )
    for calibration, message in ((wrong_labels, "do not match"), (other_point, "of point")):
        path = tmp_path / "c.json"
        calibration.save(path)
        raw = load_yaml(TEMPLATE)
        raw["routing"]["conformal"] = str(path)
        with pytest.raises(ConfigError, match=message):
            Orchestrator(raw)


def test_sweep_tau_is_monotone():
    gate = Orchestrator(TEMPLATE).gates["tri"]
    rows = sweep_tau(gate, load_labeled(EXAMPLES / "labeled.jsonl"))
    coverages = [row.coverage for row in rows]
    assert coverages == sorted(coverages, reverse=True)
    assert rows[0].coverage == 1.0
    assert all(row.fallback_rate == pytest.approx(1 - row.coverage) for row in rows)


def test_labeled_file_errors(tmp_path):
    path = tmp_path / "bad.jsonl"
    path.write_text('{"text": "a", "label": "simple"}\n\nnot json\n')
    with pytest.raises(ValueError, match=":3"):
        load_labeled(path)
    unknown = tmp_path / "unknown.jsonl"
    unknown.write_text(json.dumps({"text": "a", "label": "zzz"}) + "\n")
    with pytest.raises(ValueError, match="unknown label"):
        sweep_tau(Orchestrator(TEMPLATE).gates["tri"], load_labeled(unknown))
    only_bad = tmp_path / "empty.jsonl"
    only_bad.write_text(json.dumps({"text": "", "label": "simple"}) + "\n")
    with pytest.raises(ValueError, match="no usable example"):
        sweep_tau(Orchestrator(TEMPLATE).gates["tri"], load_labeled(only_bad))
