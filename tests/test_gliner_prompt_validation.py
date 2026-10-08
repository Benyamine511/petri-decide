"""0.5.0 (GUIDE point 12): texts sent verbatim into a GLiNER prompt are validated.

The loader refused parentheses in label names and descriptions only. gliner2 also refuses
them, and the markers ``[P]``, ``[L]``, ``[DESCRIPTION]``..., in the instruction and in
few-shot examples (``SchemaError`` at the first request: every decision then fell back
with ``router_error``). They are now refused at load time for GLiNER points.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers import base_config
from petri_decide import ConfigError, load_config
from petri_decide.routing import build_router
from petri_decide.routing.gliner import RESERVED_MARKERS, reserved_marker
from test_routers import _fake_gliner


def _cfg(router_type="gliner", **point):
    cfg = base_config()
    cfg["routing"]["router"] = {"type": router_type}
    if router_type == "gliner-onnx":
        cfg["routing"]["router"]["export_dir"] = "export"
    cfg["routing"].update(point)
    return cfg


@pytest.mark.parametrize("router_type", ["gliner", "gliner-onnx"])
@pytest.mark.parametrize("marker", RESERVED_MARKERS)
def test_instruction_with_a_reserved_marker_is_refused(router_type, marker):
    with pytest.raises(ConfigError, match=r"routing\.tri\.instruction : .* reserved"):
        load_config(_cfg(router_type, instruction=f"Which one {marker} here?"))


def test_description_with_a_bracket_marker_is_refused():
    cfg = _cfg()
    cfg["routing"]["labels"]["auto"]["description"] = "see [EXAMPLE] below"
    with pytest.raises(ConfigError, match=r"labels\.auto\.description : '\[EXAMPLE\]'"):
        load_config(cfg)


def test_keyword_points_are_not_concerned():
    cfg = _cfg("keyword", instruction="Which one (if any)?")
    cfg["routing"]["labels"]["auto"]["description"] = "see [EXAMPLE] below"
    assert load_config(cfg).points[0].instruction == "Which one (if any)?"


def test_clean_gliner_point_loads():
    point = load_config(_cfg(instruction="Which service is concerned?")).points[0]
    assert point.instruction == "Which service is concerned?"


def test_few_shot_example_with_a_reserved_marker_is_refused(monkeypatch):
    _fake_gliner(monkeypatch, {})
    cfg = _cfg(examples=[{"text": "compute (quickly)", "expect": "auto"}])
    cfg["routing"]["router"]["few_shot"] = True
    point = load_config(cfg).points[0]
    with pytest.raises(ConfigError, match=r"examples\[0\]\.text \(few_shot\)"):
        build_router(point, Path())
    cfg["routing"]["router"]["few_shot"] = False  # control examples only: not in the prompt
    build_router(load_config(cfg).points[0], Path())


def test_reserved_marker_helper():
    assert reserved_marker("plain text") is None
    assert reserved_marker("a [L] b (c)") == "[L]"
