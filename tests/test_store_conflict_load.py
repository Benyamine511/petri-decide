"""Phase 4 (A11) : un conflit ``store`` certain est refusé dès le chargement.

Avant 0.4 : il n'était signalé que par ``verify`` ; avec ``require_verified=False`` (ou
``load_config`` seul) le workflow se chargeait et la valeur gardée dépendait de l'ordre du
lot. Seuls les cas structurellement certains sont refusés au chargement ; les autres
restent l'affaire de ``verify``.
"""

from __future__ import annotations

import pytest

from helpers import fan_config
from petri_decide import ConfigError, load_config, verify_net
from petri_decide.net.engine import certain_store_conflicts


def _shared(config, *names):
    for name in names:
        config["net"]["transitions"][name]["store"] = "cle"
    return config


def test_conflict_at_start_is_rejected():
    config = fan_config()
    net = config["net"]
    net["initial"] = {"a_in": 1, "b_in": 1}
    net["places"].remove("request")
    del net["transitions"]["split"]
    with pytest.raises(ConfigError, match="dès le départ"):
        load_config(_shared(config, "run_a", "run_b"))


def test_conflict_after_a_split_names_the_transition():
    with pytest.raises(ConfigError, match="dès que split est tirée"):
        load_config(_shared(fan_config(), "run_a", "run_b"))


def test_sequential_net_is_fine():
    assert load_config(_shared(fan_config(parallel=False), "run_a", "run_b"))


def test_distinct_stores_are_fine():
    assert certain_store_conflicts(load_config(fan_config()).net) == []


def test_shared_input_place_is_left_to_verify():
    # Une autre transition peut consommer a_in : le conflit n'est plus certain.
    config = _shared(fan_config(), "run_a", "run_b")
    config["net"]["transitions"]["steal"] = {"pre": {"a_in": 1}, "post": {"a_done": 1}}
    assert load_config(config)  # pas d'erreur au chargement


def test_order_dependent_conflict_is_still_found_by_verify():
    # a_in et b_in sont produits par deux transitions différentes : rien de certain
    # structurellement, mais l'exploration montre qu'ils finissent dans le même lot.
    config = _shared(fan_config(), "run_a", "run_b")
    net = config["net"]
    net["places"].append("relay")
    net["transitions"]["split"]["post"] = {"a_in": 1, "relay": 1}
    net["transitions"] = {
        "relay_b": {"pre": {"relay": 1}, "post": {"b_in": 1}},
        **net["transitions"],
    }
    loaded = load_config(config)
    assert certain_store_conflicts(loaded.net) == []
    kinds = [v.kind for v in verify_net(loaded.net).violations]
    assert "store_conflict" in kinds
