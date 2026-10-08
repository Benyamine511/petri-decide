"""Phase 3, point 12 : ordre d'un lot et collision de ``store``.

Avant 0.3.1, deux exécutants d'un même lot parallèle pouvaient écrire la même clé
``store`` : la valeur gardée dépendait de l'ordre du lot (``priority``, alors que
concepts.md annonçait l'ordre de déclaration), sans aucune erreur (r11 VV).
"""

from __future__ import annotations

import pytest

from helpers import fan_config
from petri_decide import Orchestrator, VerificationError, load_config, verify_net


def _shared_store(parallel=True):
    config = fan_config(parallel=parallel)
    for name in ("run_a", "run_b"):
        config["net"]["transitions"][name]["store"] = "meme_cle"
    return config


def test_same_store_in_a_parallel_batch_is_a_violation():
    report = verify_net(load_config(_shared_store()).net)
    conflicts = [v for v in report.violations if v.kind == "store_conflict"]
    assert len(conflicts) == 1
    assert "run_a et run_b" in conflicts[0].message and "'meme_cle'" in conflicts[0].message
    with pytest.raises(VerificationError):
        Orchestrator(_shared_store(), executors={"ea": lambda t: "A", "eb": lambda t: "B"})


def test_same_store_on_exclusive_branches_is_fine():
    # sans parallélisme, les deux exécutants ne sont jamais dans le même lot
    report = verify_net(load_config(_shared_store(parallel=False)).net)
    assert "store_conflict" not in [v.kind for v in report.violations]


def test_batch_results_are_applied_by_priority_then_declaration():
    config = fan_config()
    config["net"]["transitions"]["run_b"]["priority"] = 5
    result = Orchestrator(config, executors={"ea": lambda t: "A", "eb": lambda t: "B"}).run("x")
    assert result.path[1:3] == ("run_b", "run_a")
    assert result.output == "A"  # dernier appliqué
