"""Phase 3, point 6 : ``state_limit`` est contrôlé pendant l'énumération des issues.

Avant 0.3.1, un lot de k exécutants avec ``on_failure`` produisait ses 2^k successeurs
(liste complète en mémoire) avant le contrôle de ``state_limit`` (r10).
"""

from __future__ import annotations

import time

from petri_decide import load_config, verify_net


def fan_net(k: int):
    places = ["request", "done"]
    transitions = {"split": {"pre": {"request": 1}, "post": {f"in{i}": 1 for i in range(k)}}}
    for i in range(k):
        places += [f"in{i}", f"ok{i}", f"ko{i}"]
        transitions[f"e{i}"] = {
            "pre": {f"in{i}": 1},
            "post": {f"ok{i}": 1},
            "executor": "w",
            "on_failure": f"f{i}",
            "max_calls": 0,
        }
        transitions[f"f{i}"] = {"pre": {f"in{i}": 1}, "post": {f"ko{i}": 1}}
    config = {
        "net": {
            "places": places,
            "initial": {"request": 1},
            "terminal": ["done"],
            "transitions": transitions,
        }
    }
    return load_config(config).net


def test_state_limit_stops_the_enumeration_of_a_large_batch():
    net = fan_net(18)  # 2^18 = 262 144 combinaisons dans un seul lot
    start = time.perf_counter()
    report = verify_net(net, state_limit=100)
    elapsed = time.perf_counter() - start
    kinds = [v.kind for v in report.violations]
    assert kinds == ["state_limit"]
    assert report.states <= 101
    assert "lot de 18 transitions" in report.violations[0].message
    assert elapsed < 1.0


def test_small_batches_are_still_fully_explored():
    report = verify_net(fan_net(4))
    assert report.states == 2 + 2**4
    assert "state_limit" not in [v.kind for v in report.violations]
