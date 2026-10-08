"""Phase 4 : ``calibrate`` recommande un tau pour une exactitude visée ; sorties JSON.

Avant 0.4 : le balayage affichait un tableau à lire soi-même, sans recommandation ni
sortie exploitable par un script ; ``purge`` n'avait pas de sortie JSON non plus.
"""

from __future__ import annotations

import json

import pytest

from helpers import EXAMPLES, TEMPLATE
from petri_decide.routing.calibration import TauRow, recommend_tau
from test_cli import call

ROWS = [
    TauRow(0.5, 1.0, 0.70, 0.0),
    TauRow(0.6, 0.8, 0.90, 0.2),
    TauRow(0.7, 0.8, 0.90, 0.2),  # même routage, tau plus prudent
    TauRow(0.8, 0.5, 1.00, 0.5),
    TauRow(0.9, 0.0, 0.00, 1.0),
]


def test_recommend_tau_maximizes_auto_routing_at_target():
    assert recommend_tau(ROWS, 0.9).tau == 0.7
    assert recommend_tau(ROWS, 0.95).tau == 0.8
    assert recommend_tau(ROWS, 0.5).tau == 0.5
    assert recommend_tau([TauRow(0.5, 1.0, 0.6, 0.0)], 0.9) is None
    with pytest.raises(ValueError):
        recommend_tau(ROWS, 1.5)


def test_cli_recommends_a_tau():
    code, out, _ = call(
        "calibrate", TEMPLATE, EXAMPLES / "labeled.jsonl", "--target-accuracy", "90"
    )
    assert code == 0
    assert "tau recommandé : " in out and "← recommandé" in out and "tau: 0." in out


def test_cli_unreachable_target():
    code, out, _ = call(
        "calibrate", TEMPLATE, EXAMPLES / "labeled.jsonl", "--target-accuracy", "1.0"
    )
    assert code == 0
    assert "Aucun tau n'atteint 100%" in out or "tau recommandé" in out


def test_cli_sweep_json():
    code, out, _ = call(
        "calibrate", TEMPLATE, EXAMPLES / "labeled.jsonl", "--target-accuracy", "0.9", "--json"
    )
    data = json.loads(out)
    assert code == 0 and data["point"] == "tri" and data["usable"] == data["total"] > 0
    assert {"tau", "auto_rate", "accuracy", "fallback_rate"} <= set(data["rows"][0])
    assert data["target_accuracy"] == 0.9
    assert data["recommended_tau"] is None or 0 < data["recommended_tau"] < 1
    assert isinstance(data["warnings"], list)


def test_cli_conformal_json(tmp_path):
    target = tmp_path / "c.json"
    code, out, _ = call(
        "calibrate",
        TEMPLATE,
        EXAMPLES / "labeled.jsonl",
        "--conformal",
        "--out",
        target,
        "--alpha",
        "0.2",
        "--eval",
        EXAMPLES / "labeled_eval.jsonl",
        "--json",
    )
    data = json.loads(out)
    assert code == 0 and target.exists()
    assert data["mode"] == "mondrian" and set(data["labels"]) == {"simple", "complexe", "humain"}
    assert data["evaluation"]["n"] > 0 and data["evaluation"]["shared_with_calibration"] == 0


def test_eval_without_conformal_is_reported():
    code, out, _ = call(
        "calibrate", TEMPLATE, EXAMPLES / "labeled.jsonl", "--eval", EXAMPLES / "labeled.jsonl"
    )
    assert code == 0 and "--eval n'est utilisé qu'avec --conformal" in out


@pytest.mark.parametrize("bad", ["0", "abc", "150"])
def test_invalid_target(bad, capsys):
    with pytest.raises(SystemExit) as info:
        call("calibrate", TEMPLATE, EXAMPLES / "labeled.jsonl", "--target-accuracy", bad)
    assert info.value.code == 2 and "--target-accuracy" in capsys.readouterr().err


def test_purge_json(tmp_path):
    from petri_decide import FileCheckpointStore

    store = FileCheckpointStore(tmp_path)
    store.save("fini", {"finished": True})
    store.save("encours", {"finished": False})
    code, out, _ = call("purge", tmp_path, "--older-than", "0", "--json")
    data = json.loads(out)
    assert code == 0 and data == {
        "directory": str(tmp_path),
        "finished_only": True,
        "purged": ["fini"],
    }
