"""Property-based tests (hypothesis) for routing/conformal.py, proposed by the 0.5.0 review.

The tests of the "bugs / missing validations" section reproduce the bugs found in 0.5.0
(they were strict xfails in the review); they pass since 0.5.1.
"""

from __future__ import annotations

import json
import math

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from petri_decide.routing.conformal import (
    GLOBAL_KEY,
    ConformalCalibration,
    conformal_quantile,
    evaluate_conformal,
    fit_conformal,
    minimum_calibration_size,
)

SETTINGS = settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
alphas = st.floats(min_value=0.01, max_value=0.99, allow_nan=False)
scores = st.lists(st.floats(min_value=0.0, max_value=1.0, allow_nan=False), max_size=60)
LABELS = ("a", "b", "c")


@st.composite
def probas(draw, labels=LABELS):
    """Distribution over ``labels`` with sum <= 1 (router contract)."""
    raw = [draw(st.floats(min_value=0.0, max_value=1.0)) for _ in labels]
    total = sum(raw)
    if total > 1.0:
        raw = [min(1.0, x / total) for x in raw]
    return dict(zip(labels, raw, strict=False))


samples_st = st.lists(st.tuples(probas(), st.sampled_from(LABELS)), min_size=1, max_size=80)


# -- conformal_quantile / minimum_calibration_size ------------------------------------


@SETTINGS
@given(alphas)
def test_minimum_size_is_exactly_where_the_quantile_stops_being_1(alpha):
    m = minimum_calibration_size(alpha)
    assert m >= 1
    assert conformal_quantile([0.0] * m, alpha) == 0.0
    if m > 1:
        assert conformal_quantile([0.0] * (m - 1), alpha) == 1.0


@SETTINGS
@given(scores, alphas)
def test_quantile_covers_at_least_k_calibration_scores(xs, alpha):
    """Basic split conformal guarantee: at least k = ceil((n+1)(1-a)) scores <= qhat."""
    q = conformal_quantile(xs, alpha)
    n = len(xs)
    k = math.ceil(round((n + 1) * (1 - alpha), 9))
    if k > n:
        assert q == 1.0
    else:
        assert sum(s <= q for s in xs) >= k
        assert q in xs


@SETTINGS
@given(scores, alphas, alphas)
def test_quantile_is_monotone_in_alpha(xs, a1, a2):
    lo, hi = sorted((a1, a2))
    assert conformal_quantile(xs, lo) >= conformal_quantile(xs, hi)


@SETTINGS
@given(st.data(), scores, alphas)
def test_quantile_is_permutation_invariant(data, xs, alpha):
    perm = data.draw(st.permutations(xs))
    assert conformal_quantile(perm, alpha) == conformal_quantile(xs, alpha)


@SETTINGS
@given(st.one_of(st.floats(max_value=0.0), st.floats(min_value=1.0), st.just(math.nan)))
def test_alpha_outside_open_interval_is_refused(alpha):
    for fn in (lambda: conformal_quantile([0.1], alpha), lambda: minimum_calibration_size(alpha)):
        with pytest.raises(ValueError, match="alpha"):
            fn()


# -- fit / prediction_set ----------------------------------------------------------------


@SETTINGS
@given(samples_st, alphas, st.sampled_from(["global", "mondrian"]))
def test_coverage_on_the_calibration_set_is_at_least_1_minus_alpha(samples, alpha, mode):
    """On its own examples, the calibration covers >= 1-alpha (overall, and per label in
    mondrian mode): the deterministic version of the announced guarantee."""
    cal = fit_conformal(samples, LABELS, alpha=alpha, mode=mode)
    report = evaluate_conformal(cal, samples)
    assert report.coverage >= 1 - alpha - 1e-9
    if mode == "mondrian":
        for label in LABELS:
            mine = [s for s in samples if s[1] == label]
            if mine:
                assert evaluate_conformal(cal, mine).coverage >= 1 - alpha - 1e-9


@SETTINGS
@given(samples_st, alphas, st.sampled_from(["global", "mondrian"]), probas())
def test_prediction_set_is_ordered_subset_and_monotone(samples, alpha, mode, p):
    cal = fit_conformal(samples, LABELS, alpha=alpha, mode=mode)
    predicted = cal.prediction_set(p)
    assert list(predicted) == [x for x in LABELS if x in predicted]
    for label in predicted:
        bigger = {**p, label: 1.0}
        assert label in cal.prediction_set(bigger)


@SETTINGS
@given(samples_st, alphas, st.sampled_from(["global", "mondrian"]))
def test_undercalibrated_matches_counts_and_threshold(samples, alpha, mode):
    cal = fit_conformal(samples, LABELS, alpha=alpha, mode=mode)
    minimum = minimum_calibration_size(alpha)
    under = cal.undercalibrated
    if mode == "global":
        assert under in (frozenset(), frozenset(LABELS))
        assert (under == frozenset(LABELS)) == (
            len(samples) < minimum or cal.threshold(GLOBAL_KEY) <= 1e-12
        )
    else:
        for label in LABELS:
            expected = cal.counts[label] < minimum or cal.threshold(label) <= 1e-12
            assert (label in under) == expected
    # an undercalibrated label always produces a warning in mondrian mode
    if mode == "mondrian":
        for label in LABELS:
            if cal.counts[label] < minimum:
                assert any(repr(label) in w for w in cal.warnings)


@SETTINGS
@given(samples_st, alphas, st.sampled_from(["global", "mondrian"]), st.text(max_size=10))
def test_roundtrip_dict_json_and_fingerprint(samples, alpha, mode, point):
    cal = fit_conformal(samples, LABELS, alpha=alpha, mode=mode, point=point)
    again = ConformalCalibration.from_dict(json.loads(json.dumps(cal.to_dict())))
    assert again == cal
    assert again.fingerprint == cal.fingerprint
    # idempotence
    assert ConformalCalibration.from_dict(again.to_dict()) == again


def test_save_load_roundtrip(tmp_path):
    cal = fit_conformal([({"a": 0.9, "b": 0.05, "c": 0.05}, "a")] * 30, LABELS, point="é")
    cal.save(tmp_path / "c.json")
    assert ConformalCalibration.load(tmp_path / "c.json") == cal


# -- bugs / missing validations -------------------------------------------------------------


@pytest.mark.parametrize("mode", ["Global", "MONDRIAN", "per-label", ""])
def test_fit_conformal_rejects_unknown_mode(mode):
    with pytest.raises(ValueError, match="mode"):
        fit_conformal([({"a": 0.9, "b": 0.1, "c": 0.0}, "a")] * 20, LABELS, mode=mode)


def test_calibration_constructor_rejects_unknown_mode():
    with pytest.raises(ValueError, match="mode"):
        ConformalCalibration(
            alpha=0.1, mode="foo", labels=("a",), qhat={"a": 0.1}, counts={"a": 50}
        )  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [math.nan, math.inf, -0.2, 1.5])
def test_fit_conformal_rejects_invalid_probabilities(bad):
    samples = [({"a": 0.9, "b": 0.05, "c": 0.05}, "a")] * 20 + [
        ({"a": bad, "b": 0.0, "c": 0.0}, "a")
    ]
    with pytest.raises(ValueError, match=r"a probability in \[0, 1\] is expected"):
        fit_conformal(samples, LABELS)


@settings(max_examples=500, deadline=None)
@given(st.lists(st.floats(0.0, 1.0), min_size=9, max_size=40), st.integers(0, 40), alphas)
@example(
    xs=[
        0.84,
        0.76,
        0.42,
        0.26,
        0.51,
        0.40,
        0.78,
        0.30,
        0.48,
        0.58,
        0.90,
        0.98,
        0.25,
        0.50,
        0.90,
        0.95,
        0.55,
        0.60,
        0.20,
        0.1,
        0.3,
    ],
    i=10,
    alpha=0.1,
)
def test_nan_score_is_never_more_permissive_than_worst_score(xs, i, alpha):
    """A NaN score (NaN probability) counts at worst as the maximal nonconformity."""
    i = min(i, len(xs))
    with_nan = conformal_quantile([*xs[:i], math.nan, *xs[i:]], alpha)
    worst = conformal_quantile([*xs[:i], 1.0, *xs[i:]], alpha)
    assert with_nan >= worst


def test_duplicate_labels_are_refused():
    with pytest.raises(ValueError, match="duplicate labels"):
        fit_conformal([({"a": 0.9}, "a")] * 10, ["a", "a"])
