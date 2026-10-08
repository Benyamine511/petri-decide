"""Phase 3, item 16: unambiguous calibration messages.

In 0.3.0: "couverture" (coverage) meant two different measures (share routed
automatically in the tau sweep, true label in the predicted set in conformal mode), the
number shown counted the ignored malformed inputs, and evaluating on the calibration set
itself passed without a warning.
"""

from __future__ import annotations

import json

from helpers import EXAMPLES, TEMPLATE
from test_cli import call


def test_sweep_says_auto_routing_and_counts_usable_examples(tmp_path):
    labeled = tmp_path / "l.jsonl"
    lines = (EXAMPLES / "labeled.jsonl").read_text(encoding="utf-8").splitlines()
    extra = json.dumps({"text": "   ", "label": "simple"})  # malformed: ignored
    labeled.write_text("\n".join([*lines, extra]) + "\n", encoding="utf-8")
    code, out, _ = call("calibrate", TEMPLATE, labeled)
    assert code == 0
    assert f"{len(lines)} usable examples (1 malformed input(s) ignored" in out
    header = out.splitlines()[1]
    assert "auto routing" in header and "coverage" not in header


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
        EXAMPLES / "labeled.jsonl",  # same set: to be reported
    )
    assert code == 0
    assert "conformal coverage" in out and "true label in the predicted set" in out
    assert "also appear in the calibration set" in out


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
    assert code == 0 and "also appear" not in out


def test_shared_examples_helper():
    from petri_decide.routing.calibration import LabeledSample, shared_examples

    a = [LabeledSample("Résume ce texte.", "simple")]
    b = [LabeledSample("  résume  CE texte. ", "simple"), LabeledSample("Autre", "simple")]
    assert shared_examples(a, b) == ["  résume  CE texte. "]
