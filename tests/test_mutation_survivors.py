"""Tests review T-MUT (0.5.1): kill the significant mutmut survivors of gate and conformal.

Each test pins a behavior that a surviving mutant of the 0.5.0 run changed without any
test noticing (review §6): boundaries (alpha = 1, n = 1, n = minimum, non-round alpha,
probability exactly at the threshold), the ``global`` mode read back, the numeric
values of ``evaluate_conformal`` and every field of the decisions traced in the audit.
"""

from __future__ import annotations

import math

import pytest

from helpers import FixedRouter
from petri_decide import ConformalCalibration, ContractViolation
from petri_decide.audit import sha256_text
from petri_decide.routing import (
    Constraint,
    DecisionGate,
    DecisionPoint,
    LabelSpec,
    conformal_quantile,
    evaluate_conformal,
    fit_conformal,
)
from petri_decide.routing.conformal import minimum_calibration_size
from petri_decide.routing.gate import Decision, Reason

LABELS = (LabelSpec("a", "ta"), LabelSpec("b", "tb"), LabelSpec("h", "th"))
NAMES = ("a", "b", "h")


def _point(**kw):
    defaults = {
        "name": "p",
        "source": "s",
        "labels": LABELS,
        "fallback": "fb",
        "error": "err",
        "tau": 0.6,
        "detectors": (),
    }
    return DecisionPoint(**{**defaults, **kw})


def _gate(probabilities, registry=None, **kw):
    return DecisionGate(_point(**kw), FixedRouter(probabilities), registry or {})


def _mondrian(qhat, counts=None, alpha=0.1):
    return ConformalCalibration(
        alpha=alpha,
        mode="mondrian",
        labels=NAMES,
        qhat=qhat,
        counts=counts if counts is not None else dict.fromkeys(NAMES, 100),
    )


# -- conformal: boundaries ------------------------------------------------------------


@pytest.mark.parametrize("alpha", [0.0, 1.0])
def test_alpha_bounds_are_both_excluded(alpha):
    with pytest.raises(ValueError, match=r"alpha must be in \]0, 1\["):
        conformal_quantile([0.1, 0.2], alpha)
    with pytest.raises(ValueError, match=r"alpha must be in \]0, 1\["):
        minimum_calibration_size(alpha)
    with pytest.raises(ValueError, match=r"alpha must be in \]0, 1\["):
        fit_conformal([({"a": 1.0}, "a")], NAMES, alpha=alpha)


def test_quantile_of_a_single_score():
    assert conformal_quantile([0.3], 0.5) == 0.3  # k = ceil(2 x 0.5) = 1 <= n = 1
    assert conformal_quantile([], 0.5) == 1.0


def test_non_round_alpha_keeps_the_ceiling_of_the_rank():
    # (1 - 0.07) / 0.07 = 13.29: rounded to 9 decimals then ceiled -> 14 (not 13).
    assert minimum_calibration_size(0.07) == 14
    # n = 10: (n + 1)(1 - 0.07) = 10.23 -> k = 11 > n: no guarantee yet, quantile 1.0.
    scores = [i / 20 for i in range(10)]
    assert conformal_quantile(scores, 0.07) == 1.0
    # n = 13: 14 x 0.93 = 13.02 -> k = 14 > 13 as well; n = 14: k = 14 -> the maximum.
    assert conformal_quantile([i / 20 for i in range(13)], 0.07) == 1.0
    assert conformal_quantile([i / 20 for i in range(14)], 0.07) == 13 / 20


def test_probability_exactly_at_the_threshold_is_kept():
    calibration = _mondrian({"a": 0.25, "b": 0.5, "h": 0.5})
    at = calibration.threshold("a") - 1e-12  # the tolerance is part of the rule
    assert calibration.prediction_set({"a": at, "b": 0.0, "h": 0.0}) == ("a",)
    assert calibration.prediction_set({"a": at - 1e-9, "b": 0.0, "h": 0.0}) == ()


def test_a_label_missing_from_the_probabilities_counts_as_zero():
    calibration = _mondrian({"a": 0.25, "b": 0.25, "h": 1.0})  # h: zero threshold
    assert calibration.prediction_set({"b": 0.9}) == ("b", "h")


def test_global_calibration_reads_back():
    samples = [({"a": 0.9, "b": 0.05, "h": 0.05}, "a")] * 20
    calibration = fit_conformal(samples, NAMES, alpha=0.1, mode="global", point="p")
    again = ConformalCalibration.from_dict(calibration.to_dict())
    assert again == calibration
    assert again.mode == "global" and set(again.qhat) == {"*"}
    assert again.prediction_set({"a": 0.9, "b": 0.05, "h": 0.05}) == ("a",)


def test_true_label_missing_from_the_probabilities_is_the_worst_score():
    calibration = fit_conformal([({"a": 1.0}, "b")] * 20, NAMES, alpha=0.1)
    assert calibration.qhat["b"] == 1.0  # score 1 - 0: never confidently predicted


def test_warnings_start_strictly_below_the_minimum():
    minimum = minimum_calibration_size(0.1)
    assert minimum == 9
    exact = [({"a": 0.9, "b": 0.05, "h": 0.05}, "a")] * minimum
    assert fit_conformal(exact, NAMES, alpha=0.1, mode="global").warnings == ()
    short = fit_conformal(exact[:-1], NAMES, alpha=0.1, mode="global")
    assert len(short.warnings) == 1 and "8 examples < 9" in short.warnings[0]
    mondrian = fit_conformal(exact, ["a"], alpha=0.1)
    assert mondrian.warnings == ()
    assert len(fit_conformal(exact[:-1], ["a"], alpha=0.1).warnings) == 1


def test_evaluate_conformal_measures_every_value():
    calibration = _mondrian({"a": 0.5, "b": 0.5, "h": 0.5})  # thresholds 0.5
    samples = [
        ({"a": 0.9, "b": 0.0, "h": 0.0}, "a"),  # {a}: singleton, right
        ({"a": 0.9, "b": 0.0, "h": 0.0}, "b"),  # {a}: singleton, wrong, not covered
        ({"a": 0.6, "b": 0.6, "h": 0.0}, "b"),  # {a, b}: ambiguous, covered
        ({"a": 0.1, "b": 0.1, "h": 0.1}, "h"),  # {}: empty, not covered
    ]
    report = evaluate_conformal(calibration, samples)
    assert report.n == 4
    assert report.coverage == 2 / 4
    assert report.singleton_rate == 2 / 4
    assert report.singleton_accuracy == 1 / 2
    assert report.mean_set_size == (1 + 1 + 2 + 0) / 4
    nothing = evaluate_conformal(calibration, samples[2:])
    assert math.isnan(nothing.singleton_accuracy) and nothing.singleton_rate == 0.0


# -- gate: decision fields ---------------------------------------------------------------


def test_decision_to_dict_and_redirected():
    decision = Decision.route(
        "p",
        "ta",
        label="a",
        score=0.8,
        reason=Reason.CONFIDENT,
        probabilities={"a": 0.8},
        flags=("pii",),
        prediction_set=("a",),
        content_hash="sha256:x",
    )
    assert decision.to_dict() == {
        "point": "p",
        "transition": "ta",
        "label": "a",
        "score": 0.8,
        "reason": "confident",
        "probabilities": {"a": 0.8},
        "flags": ["pii"],
        "prediction_set": ["a"],
        "content_hash": "sha256:x",
    }
    moved = decision.redirected("fb", Reason.NOT_ENABLED)
    assert (moved.transition, moved.reason, moved.label) == ("fb", "confident+not_enabled", "a")
    assert moved.reasons == (Reason.CONFIDENT, Reason.NOT_ENABLED)
    assert Decision.fallback("p", "fb", Reason.BELOW_TAU).to_dict()["prediction_set"] is None


def test_sum_exactly_at_the_tolerance_is_accepted():
    accepted = _gate({"a": 1.0, "b": 1e-6, "h": 0.0}, tau=0.5)
    assert accepted.decide("x").label == "a"
    with pytest.raises(ContractViolation, match="sum > 1"):
        _gate({"a": 1.0, "b": 2e-6, "h": 0.0}).decide("x")


def test_the_point_instruction_reaches_the_router():
    seen = []

    class Recording:
        def probabilities(self, text, labels, instruction):
            seen.append((tuple(label.name for label in labels), instruction))
            return {"a": 1.0, "b": 0.0, "h": 0.0}

    gate = DecisionGate(_point(instruction="Classe la demande"), Recording(), {})
    gate.decide("x")
    assert seen == [(NAMES, "Classe la demande")]


def _flagging(*names):
    return {name: (lambda text, n=name: n in text) for name in names}


def test_inactive_constraint_before_an_active_redirect():
    constraints = (
        Constraint(when="f1", forbid=("a",), redirect="b"),
        Constraint(when="f2", forbid=("h",), redirect="b"),
    )
    gate = _gate(
        {"a": 0.2, "b": 0.3, "h": 0.5},
        _flagging("f1", "f2"),
        detectors=("f1", "f2"),
        constraints=constraints,
    )
    probabilities, flags = gate.score("texte f2")
    assert flags == ("f2",)
    assert probabilities == {"a": 0.2, "b": 0.8, "h": 0.0}


def test_label_already_moved_does_not_stop_the_next_ones():
    constraints = (
        Constraint(when="f1", forbid=("a",), redirect="b"),
        Constraint(when="f1", forbid=("a", "h"), redirect="b"),
    )
    gate = _gate(
        {"a": 0.2, "b": 0.3, "h": 0.5}, _flagging("f1"), detectors=("f1",), constraints=constraints
    )
    probabilities, _ = gate.score("texte f1")
    assert probabilities == {"a": 0.0, "b": 1.0, "h": 0.0}


def test_malformed_decision_fields():
    decision = _gate({"a": 1.0, "b": 0.0, "h": 0.0}).decide(None)
    assert decision == Decision.fallback(
        "p", "err", Reason.MALFORMED, content_hash=sha256_text(repr(None))
    )
    assert decision.probabilities == {} and decision.point == "p"


def test_all_forbidden_decision_fields():
    constraints = (Constraint(when="f1", forbid=NAMES),)
    gate = _gate(
        {"a": 0.2, "b": 0.7, "h": 0.1}, _flagging("f1"), detectors=("f1",), constraints=constraints
    )
    decision = gate.decide("texte f1", content_hash="sha256:c")
    assert decision.to_dict() == {
        "point": "p",
        "transition": "fb",
        "label": None,
        "score": 0.0,
        "reason": "all_forbidden",
        "probabilities": {"a": 0.0, "b": 0.0, "h": 0.0},
        "flags": ["f1"],
        "prediction_set": None,
        "content_hash": "sha256:c",
    }


def test_conformal_fallback_and_below_tau_fields():
    calibration = _mondrian({"a": 0.7, "b": 0.7, "h": 0.7})  # thresholds 0.3
    gate = _gate({"a": 0.35, "b": 0.6, "h": 0.05}, conformal=calibration)
    ambiguous = gate.decide("x", content_hash="sha256:c")
    assert (ambiguous.transition, ambiguous.label, ambiguous.reason) == (
        "fb",
        None,
        "conformal_ambiguous",
    )
    assert ambiguous.score == 0.6  # best label by probability, not by name
    assert (ambiguous.point, ambiguous.flags, ambiguous.content_hash) == ("p", (), "sha256:c")
    assert ambiguous.prediction_set == ("a", "b")
    below = _gate({"a": 0.5, "b": 0.3, "h": 0.2}).decide("x", content_hash="sha256:d")
    assert below == Decision.fallback(
        "p",
        "fb",
        Reason.BELOW_TAU,
        score=0.5,
        probabilities={"a": 0.5, "b": 0.3, "h": 0.2},
        content_hash="sha256:d",
    )


def test_confident_and_singleton_decision_fields():
    confident = _gate({"a": 0.2, "b": 0.7, "h": 0.1}).decide("x", content_hash="sha256:e")
    assert confident == Decision.route(
        "p",
        "tb",
        label="b",
        score=0.7,
        reason=Reason.CONFIDENT,
        probabilities={"a": 0.2, "b": 0.7, "h": 0.1},
        content_hash="sha256:e",
    )
    calibration = _mondrian({"a": 0.5, "b": 0.5, "h": 0.5})
    single = _gate({"a": 0.1, "b": 0.8, "h": 0.1}, conformal=calibration).decide("x")
    assert (single.label, single.score, single.prediction_set) == ("b", 0.8, ("b",))
    assert single.reason == "conformal_singleton" and single.point == "p"
