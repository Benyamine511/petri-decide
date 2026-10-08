"""Phase 3, point 17 : une seule règle de franchissabilité et une seule règle de seuil.

Avant 0.3.1, ``engine._has_tokens`` recopiait ``Net.enabled`` et ``sweep_tau``
recopiait (sous une autre forme) le choix du seuil et la règle « probabilité nulle »
de la porte : une correction faite d'un côté pouvait être oubliée de l'autre. Les tests
d'équivalence ci-dessous comparent la porte et le balayage sur des cas variés (zéros,
égalités, probabilité exactement au seuil, labels avec leur propre ``tau``).
"""

from __future__ import annotations

import itertools
import random

import pytest

from helpers import FixedRouter
from petri_decide.net import engine, model
from petri_decide.routing import DecisionGate, DecisionPoint, LabeledSample, LabelSpec, sweep_tau
from petri_decide.routing import point as point_module


def test_engine_uses_the_net_rule():
    assert not hasattr(engine, "_has_tokens")
    assert engine.has_tokens is model.has_tokens


@pytest.mark.parametrize(
    ("marking", "pre", "expected"),
    [
        ({}, {}, True),
        ({"a": 1}, {"a": 1}, True),
        ({"a": 1}, {"a": 2}, False),
        ({"a": 2, "b": 0}, {"a": 1, "b": 1}, False),
        ({"a": 2, "b": 3}, {"a": 2, "b": 1}, True),
    ],
)
def test_has_tokens(marking, pre, expected):
    assert model.has_tokens(marking, pre) is expected


@pytest.mark.parametrize(
    ("probability", "threshold", "expected"),
    [(0.0, 0.0, False), (0.5, 0.5, True), (0.49, 0.5, False), (1e-9, 0.0, True)],
)
def test_routes_automatically(probability, threshold, expected):
    assert point_module.routes_automatically(probability, threshold) is expected


LABELS = (LabelSpec("a", "ta"), LabelSpec("b", "tb", tau=0.9), LabelSpec("c", "tc", tau=0.2))


def make_point(tau=0.6):
    return DecisionPoint(name="p", source="s", labels=LABELS, fallback="fb", tau=tau, detectors=())


def test_threshold_prefers_the_label_tau():
    point = make_point()
    assert point.threshold("a") == 0.6
    assert point.threshold("a", 0.3) == 0.3
    assert point.threshold("b") == 0.9 and point.threshold("b", 0.3) == 0.9
    with pytest.raises(KeyError):
        point.threshold("zz")


def _cases():
    rng = random.Random(17)
    grid = (0.0, 0.2, 0.3, 0.5, 0.6, 0.9)
    cases = [dict(zip("abc", combo, strict=True)) for combo in itertools.product(grid, repeat=3)]
    cases = [c for c in cases if sum(c.values()) <= 1.0 + 1e-9]
    for _ in range(200):
        raw = [rng.random() for _ in range(3)]
        total = sum(raw) * rng.uniform(1.0, 1.5)
        cases.append({k: v / total for k, v in zip("abc", raw, strict=True)})
    return cases


@pytest.mark.parametrize("tau", [0.0, 0.2, 0.5, 0.6, 0.95])
def test_sweep_and_gate_agree(tau):
    point = make_point(tau)
    for probabilities in _cases():
        gate = DecisionGate(point, FixedRouter(probabilities), {})
        decision = gate.decide("texte")
        (row,) = sweep_tau(gate, [LabeledSample("texte", "a")], taus=(tau,))
        routed = decision.label is not None
        assert row.coverage == (1.0 if routed else 0.0), (tau, probabilities, decision)
        if routed:
            assert row.accuracy == (1.0 if decision.label == "a" else 0.0)
