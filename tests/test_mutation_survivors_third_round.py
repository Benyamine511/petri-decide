"""Third round of 0.5.1 (Tests T3-1): kill the significant mutmut survivors of 6aea400.

- ``gate.score``: the router must receive the exact text (``raw_probabilities(None)``
  survived, the test routers ignore the text);
- ``gate._content_fingerprint``: a router fingerprint that is not a ``str`` is refused
  (``... or True`` survived), and so is a ``content_hash`` that is not a ``str``;
- ``ConformalCalibration.__post_init__``: each invalid ``counts`` value is refused on its
  own (``or`` -> ``and`` survived);
- ``evaluate_conformal``: ``singleton_accuracy`` in a discriminating case (``==`` ->
  ``!=`` survived);
- ``gate._redirect_target``: a redirect to a label that is itself forbidden gives no
  target (``or`` -> ``and`` survived, caught only by the final guard).
"""

from __future__ import annotations

import pytest

from helpers import FixedRouter
from petri_decide import ConfigError, ConformalCalibration
from petri_decide.routing import Constraint, DecisionGate, evaluate_conformal
from test_mutation_survivors import NAMES, _gate, _mondrian, _point


def test_score_and_decide_pass_the_exact_text_to_the_router():
    router = FixedRouter({"a": 1.0, "b": 0.0, "h": 0.0})
    gate = DecisionGate(_point(), router, {})
    gate.score("  Texte exact, avec espaces  ")
    gate.decide("autre texte")
    assert router.calls == ["  Texte exact, avec espaces  ", "autre texte"]


class _Fingerprinted(FixedRouter):
    def __init__(self, value):
        super().__init__({"a": 1.0, "b": 0.0, "h": 0.0})
        self._value = value

    def content_fingerprint(self):
        return self._value


@pytest.mark.parametrize("value", [123, b"abc", True, ["x"]])
def test_a_router_fingerprint_that_is_not_a_str_is_refused(value):
    gate = DecisionGate(_point(), _Fingerprinted(value), {})
    with pytest.raises(ConfigError, match="content_fingerprint"):
        _ = gate.routing_context


def test_a_str_fingerprint_is_part_of_the_context_and_none_means_unavailable():
    one = DecisionGate(_point(), _Fingerprinted("aa"), {}).routing_context
    two = DecisionGate(_point(), _Fingerprinted("bb"), {}).routing_context
    assert one != two
    assert DecisionGate(_point(), _Fingerprinted(None), {}).routing_context


@pytest.mark.parametrize("value", [123, b"abc", True])
def test_a_content_hash_that_is_not_a_str_is_refused(value):
    gate = _gate({"a": 1.0, "b": 0.0, "h": 0.0})
    with pytest.raises(TypeError, match="content_hash"):
        gate.decide("x", content_hash=value)


@pytest.mark.parametrize("value", [True, -1, "3", 2.5])
def test_each_invalid_count_is_refused_on_its_own(value):
    with pytest.raises(ValueError, match="non-negative integer"):
        ConformalCalibration(
            alpha=0.1,
            mode="mondrian",
            labels=NAMES,
            qhat=dict.fromkeys(NAMES, 0.5),
            counts={"a": value, "b": 100, "h": 100},
        )


def test_singleton_accuracy_counts_only_the_right_singletons():
    calibration = _mondrian(dict.fromkeys(NAMES, 0.5))
    singleton_a = {"a": 0.9, "b": 0.05, "h": 0.05}
    report = evaluate_conformal(
        calibration, [(singleton_a, "a"), (singleton_a, "b"), (singleton_a, "b")]
    )
    assert report.singleton_rate == 1.0
    assert report.singleton_accuracy == pytest.approx(1 / 3)


def test_a_redirect_to_a_forbidden_label_gives_no_target():
    constraints = (
        Constraint(when="f", forbid=("a",), redirect="b"),
        Constraint(when="f", forbid=("b",), redirect="h"),
    )
    gate = _gate({"a": 1.0, "b": 0.0, "h": 0.0}, constraints=constraints)
    forbidden = frozenset({"a", "b"})
    assert gate._redirect_target(("a",), ("f",), forbidden) is None
    assert gate._redirect_target(("b",), ("f",), forbidden) == "h"
    assert gate._redirect_target(("a", "b"), ("f",), forbidden) is None
