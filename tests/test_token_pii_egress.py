"""TP-5: ``token-pii`` works in the gate and in the egress guard, like the ``pii`` detector.

The egress guard documents that ``pii`` and ``gliner-entities`` protect the egress
"wherever they are declared"; 0.6.0 matched the detector **name** only, so a
``pii_ner: {type: gliner-entities}`` without constraint did not guard the LLM executors.
Built-in model detectors now protect it whatever their name (``gliner-entities`` and the
new ``token-pii``).
"""

from __future__ import annotations

import copy
import sys
import types
from pathlib import Path

import pytest
import yaml

import token_pii_fakes as fakes
from petri_decide import Orchestrator
from petri_decide.routing import gliner
from petri_decide.routing.token_pii import DEFAULT_SHA256
from test_egress_guard import Capture, llm

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = yaml.safe_load((ROOT / "examples" / "workflow.yaml").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _fresh_cache():
    gliner.clear_shared_models()
    yield
    gliner.clear_shared_models()


@pytest.fixture
def seen(monkeypatch, tmp_path):
    seen: dict = {"hub": tmp_path / "hub"}
    fakes.install(monkeypatch, seen)
    monkeypatch.setitem(
        DEFAULT_SHA256,
        "onnx",
        fakes.write_model(tmp_path / "hub" / "int8", model_file="model_int8.onnx"),
    )

    class Extractor:  # fake GLiNER2 for the gliner-entities case
        def eval(self):
            return self

        def extract_entities(self, text, types_, threshold=0.5, include_confidence=False):
            return {
                "entities": {"personne": [{"text": "Jean Dupont", "confidence": 0.9}]}
                if "Dupont" in text
                else {}
            }

    auto = types.SimpleNamespace(from_pretrained=lambda model, **kw: Extractor())
    monkeypatch.setitem(sys.modules, "gliner2", types.SimpleNamespace(AutoExtractor=auto))
    return seen


def workflow(kind: str, *, constraint: bool = False) -> dict:
    config = copy.deepcopy(REFERENCE)
    config["detectors"] = {
        "pii_ner": {"type": kind, "options": {"revision": "a" * 40}}
        if kind == "gliner-entities"
        else {"type": kind}
    }
    config["routing"]["detectors"] = ["pii", "pii_ner"]
    if constraint:
        config["routing"]["constraints"].append(
            {"when": "pii_ner", "forbid": ["complexe"], "redirect": "humain"}
        )
    return config


@pytest.mark.parametrize("kind", ["token-pii", "gliner-entities"])
def test_a_builtin_model_detector_guards_the_egress_whatever_its_name(seen, kind):
    capture = Capture()
    orchestrator = Orchestrator(workflow(kind), executors={"llm": llm(capture)}, audit_key_env=None)
    result = orchestrator.run(
        "Compare les offres A et B", data={"client": "Jean Dupont est client"}
    )
    assert "Dupont" not in capture.sent
    assert result.errors  # blocked before the LLM call


def test_clean_data_still_reaches_the_llm(seen):
    capture = Capture()
    orchestrator = Orchestrator(
        workflow("token-pii"), executors={"llm": llm(capture)}, audit_key_env=None
    )
    result = orchestrator.run("Compare les offres A et B", data={"budget": "3 000 euros"})
    assert len(capture.bodies) == 1 and not result.errors  # checked, not blocked


def test_the_gate_redirects_a_name_with_a_constraint(seen):
    capture = Capture()
    orchestrator = Orchestrator(
        workflow("token-pii", constraint=True), executors={"llm": llm(capture)}, audit_key_env=None
    )
    result = orchestrator.run("Compare les offres A et B pour Jean Dupont")
    decision = result.decisions[0]
    assert "pii_ner" in decision.flags and decision.transition == "route_human"
    assert capture.bodies == []
