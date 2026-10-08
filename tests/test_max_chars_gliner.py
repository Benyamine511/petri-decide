"""GLiNER points: max_chars defaults to 2,000 and verify warns above it (0.5.0, GUIDE 7)."""

from __future__ import annotations

import pytest

from helpers import FixedRouter, base_config
from petri_decide import Orchestrator, load_config
from petri_decide.routing import DecisionGate, DecisionPoint, LabelSpec
from petri_decide.routing.point import DEFAULT_MAX_CHARS, GLINER_MAX_CHARS


def gliner_config(**point):
    config = base_config()
    config["routing"]["router"] = {"type": "gliner", "model": "some/model"}
    config["routing"].update(point)
    return config


@pytest.mark.parametrize("kind", ["gliner", "gliner-onnx"])
def test_gliner_points_default_to_2000(kind, tmp_path):
    config = base_config()
    config["routing"]["router"] = (
        {"type": kind, "model": "m"} if kind == "gliner" else {"type": kind, "export_dir": "x"}
    )
    assert load_config(config, base_dir=tmp_path).points[0].max_chars == GLINER_MAX_CHARS == 2000


def test_other_points_keep_20000():
    assert load_config(base_config()).points[0].max_chars == DEFAULT_MAX_CHARS == 20_000
    config = base_config()
    config["routing"]["router"] = {"type": "keyword"}
    assert load_config(config).points[0].max_chars == 20_000


def test_explicit_value_is_kept():
    assert load_config(gliner_config(max_chars=20_000)).points[0].max_chars == 20_000
    assert load_config(gliner_config(max_chars=500)).points[0].max_chars == 500


def test_long_inputs_are_malformed_on_a_gliner_point():
    point = load_config(gliner_config()).points[0]

    class Never:
        def probabilities(self, text, labels, instruction):  # pragma: no cover
            raise AssertionError("the router must not be called")

    gate = DecisionGate(point, Never(), {"pii": lambda text: False})
    decision = gate.decide("a" * 2001)
    assert decision.reason == "malformed" and decision.transition == "bad_input"


def test_warning_above_the_limit():
    loaded = load_config(gliner_config(max_chars=20_000)).points[0]
    warning = loaded.long_input_warning()
    assert warning is not None and "max_chars 20000 on a gliner router" in warning
    assert load_config(gliner_config()).points[0].long_input_warning() is None
    assert load_config(gliner_config(max_chars=2000)).points[0].long_input_warning() is None
    assert load_config(base_config()).points[0].long_input_warning() is None


def test_python_built_gliner_point_keeps_the_dataclass_default_but_warns():
    point = DecisionPoint(
        "p", "request", (LabelSpec("a", "go"),), "to_review", router={"type": "gliner-onnx"}
    )
    assert point.max_chars == 20_000
    assert point.long_input_warning() is not None


def test_verify_reports_the_warning():
    router = FixedRouter({"auto": 1.0, "manuel": 0.0})
    orchestrator = Orchestrator(
        gliner_config(max_chars=5000), router=router, require_verified=False
    )
    warnings = orchestrator.verify(smoke=False).warnings
    assert any("max_chars 5000 on a gliner router" in w for w in warnings)
    quiet = Orchestrator(gliner_config(), router=router, require_verified=False)
    assert not any("max_chars" in w for w in quiet.verify(smoke=False).warnings)
