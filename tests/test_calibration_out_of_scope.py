"""Out-of-scope examples in the routing calibration (``"label": "fallback"``).

Red on 0.6.0: a labeled set could only hold labels of the point (``ValueError: unknown
label 'fallback'``), so ``tau`` and the conformal thresholds were tuned without ever
seeing a request that must go to the fallback. Measured on CLINC150 (10 domains, local
TF-IDF router): at the ``tau`` recommended for 90 % or 95 % accuracy, 99.5 % of the
out-of-scope requests were routed automatically.

Rules checked:

* an example labeled ``fallback`` (the name the control ``examples`` already use) is a
  request that must not be routed automatically; when the point has a real label named
  ``fallback``, the example keeps meaning that label;
* in the ``tau`` sweep, such a request routed automatically counts as an error of the
  automatic decisions, and its rate is reported; ``recommend_tau`` can cap it;
* the conformal calibration and the temperature are fitted on the labeled requests only;
  the conformal evaluation reports the share of out-of-scope requests routed.
"""

from __future__ import annotations

import json
import math

import pytest

from helpers import TEMPLATE, FixedRouter
from petri_decide import DecisionGate, LabelSpec
from petri_decide.routing.calibration import (
    LabeledSample,
    calibrate_conformal,
    evaluate_gate,
    fit_temperature,
    recommend_tau,
    sweep_tau,
)
from petri_decide.routing.point import DecisionPoint
from test_cli import call

PROBABILITIES = {
    "a": {"a": 0.95, "b": 0.05},  # confident and right
    "b": {"a": 0.34, "b": 0.66},  # right, less confident
    "o": {"a": 0.71, "b": 0.29},  # out of scope, yet more confident than the b requests
}


def gate(labels=("a", "b")):
    def probabilities(text):
        first, second = PROBABILITIES[text[0]].values()
        return {labels[0]: first, labels[1]: second}

    router = FixedRouter(fn=probabilities)
    point = DecisionPoint(
        name="p",
        source="s",
        labels=tuple(LabelSpec(name, f"t_{name}") for name in labels),
        fallback="to_human",
        detectors=(),
    )
    return DecisionGate(point, router, {})


IN_SCOPE = [LabeledSample(f"a{i}", "a") for i in range(100)] + [
    LabeledSample(f"b{i}", "b") for i in range(100)
]
OUT_OF_SCOPE = [LabeledSample(f"o{i}", "fallback") for i in range(30)]


def row(rows, tau):
    return next(r for r in rows if math.isclose(r.tau, tau))


def test_without_out_of_scope_examples_nothing_changes():
    rows = sweep_tau(gate(), IN_SCOPE)
    assert all(r.out_of_scope == 0 and r.out_of_scope_routed == 0 for r in rows)
    assert all(math.isnan(r.out_of_scope_rate) for r in rows)
    low = row(rows, 0.6)
    assert (low.coverage, low.accuracy, low.routed, low.fallback_rate) == (1.0, 1.0, 200, 0.0)
    best = recommend_tau(rows, 0.9)
    assert best.tau == 0.65 and best.coverage == 1.0  # the highest tau routing everything


def test_out_of_scope_routed_counts_as_an_error():
    rows = sweep_tau(gate(), IN_SCOPE + OUT_OF_SCOPE)
    low = row(rows, 0.6)
    # Coverage is measured on the labeled requests; the automatic decisions include the
    # 30 out-of-scope requests routed, all wrong.
    assert (low.coverage, low.routed, low.out_of_scope, low.out_of_scope_routed) == (
        1.0,
        230,
        30,
        30,
    )
    assert low.accuracy == pytest.approx(200 / 230) and low.out_of_scope_rate == 1.0
    high = row(rows, 0.75)
    assert (high.coverage, high.routed, high.out_of_scope_routed) == (0.5, 100, 0)
    assert high.accuracy == 1.0 and high.out_of_scope_rate == 0.0


def test_recommended_tau_rejects_the_out_of_scope_requests():
    best = recommend_tau(sweep_tau(gate(), IN_SCOPE + OUT_OF_SCOPE), 0.9)
    assert best.tau >= 0.75 and best.coverage == 0.5 and best.out_of_scope_rate == 0.0


def test_recommend_tau_caps_the_out_of_scope_rate():
    # 3 out-of-scope requests in 200: accuracy alone accepts routing them...
    few = [LabeledSample(f"o{i}", "fallback") for i in range(3)]
    rows = sweep_tau(gate(), IN_SCOPE + few)
    assert recommend_tau(rows, 0.9).out_of_scope_rate == 1.0
    # ... an explicit cap does not (conservative: Wilson upper bound of the rate).
    capped = recommend_tau(rows, 0.9, max_out_of_scope_rate=0.5, conservative=False)
    assert capped.out_of_scope_rate == 0.0 and capped.tau >= 0.75
    # 3 examples cannot prove a rate below 50 % at 95 % confidence.
    assert recommend_tau(rows, 0.9, max_out_of_scope_rate=0.5) is None
    with pytest.raises(ValueError, match="max_out_of_scope_rate"):
        recommend_tau(rows, 0.9, max_out_of_scope_rate=1.5)


def test_conformal_is_fitted_on_labeled_requests_and_measures_the_out_of_scope():
    g = gate()
    with_oos = calibrate_conformal(g, IN_SCOPE + OUT_OF_SCOPE, alpha=0.1, mode="global")
    without = calibrate_conformal(g, IN_SCOPE, alpha=0.1, mode="global")
    assert with_oos.qhat == without.qhat and with_oos.counts == without.counts
    report = evaluate_gate(g, with_oos, IN_SCOPE + OUT_OF_SCOPE)
    assert report.n == 200 and report.out_of_scope == 30
    assert 0.0 <= report.out_of_scope_rate <= 1.0
    plain = evaluate_gate(g, with_oos, IN_SCOPE)
    assert plain.out_of_scope == 0 and math.isnan(plain.out_of_scope_rate)
    assert (plain.coverage, plain.singleton_rate) == (report.coverage, report.singleton_rate)


def test_temperature_is_fitted_on_labeled_requests():
    g = gate()
    assert fit_temperature(g, IN_SCOPE + OUT_OF_SCOPE) == fit_temperature(g, IN_SCOPE)


def test_only_out_of_scope_examples_is_an_error():
    with pytest.raises(ValueError, match="no usable example"):
        sweep_tau(gate(), OUT_OF_SCOPE)


def test_a_label_named_fallback_keeps_its_meaning():
    g = gate(labels=("a", "fallback"))
    samples = [LabeledSample("a1", "a"), LabeledSample("o1", "fallback")]
    rows = sweep_tau(g, samples)
    assert all(r.out_of_scope == 0 for r in rows)  # "fallback" is a label of this point
    with pytest.raises(ValueError, match="unknown label"):
        sweep_tau(gate(), [LabeledSample("a1", "c")])


def labeled_file(tmp_path):
    lines = [
        {"text": "Résume ce paragraphe.", "label": "simple"},
        {"text": "Traduis la notice en anglais.", "label": "simple"},
        {"text": "Compare les offres A et B.", "label": "complexe"},
        {"text": "Analyse ce contrat et recommande une option.", "label": "complexe"},
        {"text": "Je veux déposer une plainte.", "label": "humain"},
        {"text": "Quelle est la météo demain ?", "label": "fallback"},
        {"text": "Résume la météo de demain.", "label": "fallback"},
    ]
    path = tmp_path / "labeled.jsonl"
    path.write_text(
        "\n".join(json.dumps(line, ensure_ascii=False) for line in lines), encoding="utf-8"
    )
    return path


def test_cli_sweep_reports_the_out_of_scope_requests(tmp_path):
    labeled = labeled_file(tmp_path)
    code, out, _ = call("calibrate", TEMPLATE, labeled, "--target-accuracy", "0.5")
    assert code == 0 and "2 out-of-scope example(s) (label fallback)" in out
    assert "out of scope routed" in out
    code, out, _ = call(
        "calibrate",
        TEMPLATE,
        labeled,
        "--target-accuracy",
        "0.5",
        "--max-out-of-scope",
        "0.4",
        "--observed-accuracy",
        "--json",
    )
    data = json.loads(out)
    assert code == 0 and data["out_of_scope"] == 2 and data["max_out_of_scope"] == 0.4
    assert {"out_of_scope_routed", "out_of_scope_rate"} <= set(data["rows"][0])


def test_cli_conformal_evaluation_reports_the_out_of_scope_requests(tmp_path):
    labeled = labeled_file(tmp_path)
    code, out, _ = call(
        "calibrate",
        TEMPLATE,
        labeled,
        "--conformal",
        "--mode",
        "global",
        "--alpha",
        "0.5",
        "--out",
        tmp_path / "c.json",
        "--eval",
        labeled,
        "--json",
    )
    data = json.loads(out)
    assert code == 0 and data["evaluation"]["out_of_scope"] == 2
    assert 0.0 <= data["evaluation"]["out_of_scope_rate"] <= 1.0
