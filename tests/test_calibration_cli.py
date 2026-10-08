"""Phase 3, point 16 : messages de calibration sans ambiguïté.

Avant 0.3.1 : « couverture » désignait deux mesures différentes (part routée
automatiquement dans le balayage de tau, label vrai dans l'ensemble prédit en conforme),
le nombre affiché comptait les entrées malformées ignorées, et évaluer sur le jeu de
calibration lui-même passait sans avertissement.
"""

from __future__ import annotations

import json

from helpers import EXAMPLES, TEMPLATE
from test_cli import call


def test_sweep_says_auto_routing_and_counts_usable_examples(tmp_path):
    labeled = tmp_path / "l.jsonl"
    lines = (EXAMPLES / "labeled.jsonl").read_text(encoding="utf-8").splitlines()
    extra = json.dumps({"text": "   ", "label": "simple"})  # malformée : ignorée
    labeled.write_text("\n".join([*lines, extra]) + "\n", encoding="utf-8")
    code, out, _ = call("calibrate", TEMPLATE, labeled)
    assert code == 0
    assert f"{len(lines)} exemples exploitables (1 entrée(s) malformée(s) ignorée(s)" in out
    header = out.splitlines()[1]
    assert "routage auto" in header and "couverture" not in header


def test_conformal_eval_labels_and_disjointness_warning(tmp_path):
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
        EXAMPLES / "labeled.jsonl",  # même jeu : à signaler
    )
    assert code == 0
    assert "couverture conforme" in out and "label vrai dans l'ensemble prédit" in out
    assert "figurent aussi dans le jeu de calibration" in out


def test_disjoint_sets_have_no_warning(tmp_path):
    code, out, _ = call(
        "calibrate",
        TEMPLATE,
        EXAMPLES / "labeled.jsonl",
        "--conformal",
        "--out",
        tmp_path / "c.json",
        "--alpha",
        "0.2",
        "--eval",
        EXAMPLES / "labeled_eval.jsonl",
    )
    assert code == 0 and "figurent aussi" not in out


def test_shared_examples_helper():
    from petri_decide.routing.calibration import LabeledSample, shared_examples

    a = [LabeledSample("Résume ce texte.", "simple")]
    b = [LabeledSample("  résume  CE texte. ", "simple"), LabeledSample("Autre", "simple")]
    assert shared_examples(a, b) == ["  résume  CE texte. "]
