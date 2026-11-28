"""0.5.1: validation in the Python API (RevueCode M4, m1), conformal set computed before
redirection (M1) and calibration bound to its routing context (M2)."""

from __future__ import annotations

import json
import math

import pytest

from helpers import EXAMPLES, TEMPLATE, load_yaml
from petri_decide import ConfigError, Orchestrator
from petri_decide.routing import (
    ConformalCalibration,
    Constraint,
    DecisionGate,
    DecisionPoint,
    LabelSpec,
    calibrate_conformal,
    load_labeled,
)

LABELS = (LabelSpec("cloud", "t_cloud"), LabelSpec("local", "t_local"), LabelSpec("humain", "t_h"))


class Fixed:
    def __init__(self, probabilities: dict[str, float]) -> None:
        self.p = probabilities

    def probabilities(self, text, labels, instruction):
        return self.p


def _point(**kw):
    return DecisionPoint(name="p", source="s", labels=LABELS, fallback="fb", error="err", **kw)


def _cal(qhat=0.5, labels=("cloud", "local", "humain"), **kw):
    return ConformalCalibration(
        alpha=0.1,
        mode="mondrian",
        labels=labels,
        qhat=dict.fromkeys(labels, qhat),
        counts=dict.fromkeys(labels, 50),
        **kw,
    )


# -- M4: DecisionGate -------------------------------------------------------------------


def test_gate_refuses_an_unknown_redirect():
    point = _point(constraints=(Constraint("pii", ("cloud",), redirect="zzz"),))
    with pytest.raises(ConfigError, match=r"redirect.*'zzz'"):
        DecisionGate(point, Fixed({}), {"pii": lambda t: True})


def test_gate_refuses_an_unknown_forbidden_label():
    point = _point(constraints=(Constraint("pii", ("zzz",)),))
    with pytest.raises(ConfigError, match=r"forbid.*'zzz'"):
        DecisionGate(point, Fixed({}), {"pii": lambda t: True})


def test_gate_refuses_a_calibration_of_other_labels():
    point = _point(conformal=_cal(labels=("x", "y")))
    with pytest.raises(ConfigError, match="calibrated labels"):
        DecisionGate(point, Fixed({}), {"pii": lambda t: False})


# -- M4: ConformalCalibration -----------------------------------------------------------


@pytest.mark.parametrize(
    ("qhat", "message"),
    [
        ({"cloud": 0.5}, "qhat incomplete"),
        ({"cloud": 1.5, "local": 0.1, "humain": 0.1}, r"\[0, 1\]"),
    ],
)
def test_calibration_refuses_inconsistent_thresholds(qhat, message):
    with pytest.raises(ValueError, match=message):
        ConformalCalibration(
            alpha=0.1, mode="mondrian", labels=("cloud", "local", "humain"), qhat=qhat, counts={}
        )


def test_calibration_refuses_a_nan_threshold():
    with pytest.raises(ValueError, match=r"\[0, 1\]"):
        ConformalCalibration(
            alpha=0.1, mode="global", labels=("a",), qhat={"*": math.nan}, counts={}
        )


def test_calibration_mappings_are_frozen():
    qhat = {"cloud": 0.5, "local": 0.5, "humain": 0.5}
    calibration = ConformalCalibration(
        alpha=0.1, mode="mondrian", labels=tuple(qhat), qhat=qhat, counts={}
    )
    fingerprint = calibration.fingerprint
    qhat["cloud"] = 0.0  # the caller's dict is copied
    assert calibration.qhat["cloud"] == 0.5
    with pytest.raises(TypeError, match="does not support item assignment"):
        calibration.qhat["cloud"] = 0.0  # type: ignore[index]
    with pytest.raises(TypeError, match="does not support item assignment"):
        calibration.counts["cloud"] = 1  # type: ignore[index]
    assert calibration.fingerprint == fingerprint


# -- m1: malformed calibration files ----------------------------------------------------


@pytest.mark.parametrize(
    "data",
    [
        [],
        {
            "format": "petri-decide/conformal@1",
            "alpha": 0.1,
            "mode": "global",
            "labels": ["a"],
            "qhat": [1],
        },
        {
            "format": "petri-decide/conformal@1",
            "alpha": 0.1,
            "mode": "global",
            "labels": 3,
            "qhat": {"*": 0.1},
        },
    ],
)
def test_malformed_calibration_is_a_value_error(data):
    with pytest.raises(ValueError, match="calibration"):
        ConformalCalibration.from_dict(data)


def test_malformed_calibration_file_is_a_config_error(tmp_path):
    path = tmp_path / "c.json"
    path.write_text(json.dumps([]), encoding="utf-8")
    raw = load_yaml(TEMPLATE)
    raw["routing"]["conformal"] = str(path)
    with pytest.raises(ConfigError, match="unreadable calibration"):
        Orchestrator(raw)


# -- M1: conformal set computed on the router probabilities, before redirection ---------


def test_redirected_label_is_not_a_conformal_singleton():
    """RevueCode M1: ``local`` (0.35, under its 0.5 threshold) came out as a singleton."""
    point = _point(
        constraints=(Constraint("pii", ("cloud",), redirect="local"),), conformal=_cal(qhat=0.5)
    )
    gate = DecisionGate(
        point, Fixed({"cloud": 0.60, "local": 0.35, "humain": 0.05}), {"pii": lambda t: True}
    )
    decision = gate.decide("texte")
    assert decision.reason != "conformal_singleton"
    assert decision.reason == "conformal_redirected"
    assert decision.label == "local"
    assert decision.prediction_set == ()
    assert decision.probabilities["cloud"] == 0.0


def test_redirect_to_several_targets_goes_to_the_fallback():
    point = _point(
        constraints=(
            Constraint("pii", ("cloud",), redirect="local"),
            Constraint("pii", ("humain",), redirect=None),
        ),
        conformal=_cal(qhat=0.6),
    )
    gate = DecisionGate(
        point, Fixed({"cloud": 0.48, "local": 0.07, "humain": 0.45}), {"pii": lambda t: True}
    )
    decision = gate.decide("texte")
    # raw set {cloud, humain}: both forbidden, but humain has no redirect target
    assert decision.reason == "conformal_empty"
    assert decision.label is None and decision.transition == "fb"


def test_redirect_of_several_labels_to_one_target():
    point = _point(
        constraints=(Constraint("pii", ("cloud", "humain"), redirect="local"),),
        conformal=_cal(qhat=0.6),
    )
    gate = DecisionGate(
        point, Fixed({"cloud": 0.5, "local": 0.05, "humain": 0.45}), {"pii": lambda t: True}
    )
    decision = gate.decide("texte")
    assert decision.reason == "conformal_redirected"
    assert (decision.label, decision.transition) == ("local", "t_local")


def test_redirect_without_target_is_conformal_empty():
    point = _point(constraints=(Constraint("pii", ("cloud",)),), conformal=_cal(qhat=0.5))
    gate = DecisionGate(
        point, Fixed({"cloud": 0.60, "local": 0.35, "humain": 0.05}), {"pii": lambda t: True}
    )
    decision = gate.decide("texte")
    assert decision.reason == "conformal_empty"
    assert decision.label is None and decision.transition == "fb"


# -- M2: calibration bound to its routing context ---------------------------------------


def _calibrated_config(tmp_path):
    orch = Orchestrator(TEMPLATE)
    calibration = calibrate_conformal(
        orch.gates["tri"], load_labeled(EXAMPLES / "labeled.jsonl"), alpha=0.2
    )
    path = tmp_path / "tri.conformal.json"
    calibration.save(path)
    raw = load_yaml(TEMPLATE)
    raw["routing"]["conformal"] = str(path)
    return raw, calibration


def test_calibration_records_its_routing_context(tmp_path):
    raw, calibration = _calibrated_config(tmp_path)
    data = calibration.to_dict()
    assert data["format"] == "petri-decide/conformal@2"
    assert data["context"].startswith("sha256:")
    Orchestrator(raw)  # same context: accepted


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r["routing"].__setitem__("temperature", 0.5),
        lambda r: r["routing"]["labels"]["simple"].__setitem__("description", "autre chose"),
        lambda r: r["routing"].__setitem__("instruction", "Autre instruction"),
        lambda r: r["routing"]["router"].__setitem__("weight", 2.0),
    ],
)
def test_stale_calibration_is_refused(tmp_path, change):
    raw, _ = _calibrated_config(tmp_path)
    change(raw)
    with pytest.raises(ConfigError, match="routing context"):
        Orchestrator(raw)
