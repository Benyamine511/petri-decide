"""0.5.0, GUIDE point 8: built-in ``gliner-entities`` detector (pii rules OR GLiNER2 entities)."""

from __future__ import annotations

import io
import json
import sys
import types

import pytest
import yaml

from helpers import FixedRouter, base_config
from petri_decide import ConfigError, Orchestrator, load_config
from petri_decide.cli import main
from petri_decide.doctor import diagnose
from petri_decide.routing import gliner
from petri_decide.routing.entities import (
    DEFAULT_ENTITIES,
    GlinerEntitiesDetector,
    build_entities_detector,
)

NAME = "c'est Benjamin Ruiz à l'appareil, réserve-moi un taxi"
FIRST_NAME = "dis à Alexa de lancer la musique"
CLEAN = "quel temps fera-t-il demain à Lyon"
EMAIL = "écrivez à jean.dupont@example.com"


@pytest.fixture(autouse=True)
def _fresh_cache():
    gliner.clear_shared_models()
    yield
    gliner.clear_shared_models()


@pytest.fixture
def fake(monkeypatch):
    seen: dict = {"calls": [], "loads": []}

    class Extractor:
        def eval(self):
            return self

        def extract_entities(self, text, types_, threshold=0.5, include_confidence=False):
            seen["calls"].append((text, dict(types_), threshold, include_confidence))
            found: dict = {}
            if "Benjamin Ruiz" in text:
                found["personne"] = [{"text": "Benjamin Ruiz", "confidence": 0.31}]
            if "Alexa" in text:
                found["personne"] = [{"text": "Alexa", "confidence": 0.4}]
            if "12 rue" in text:
                found["adresse"] = ["12 rue des Lilas"]
            return {"entities": found}

    class AutoExtractor:
        @classmethod
        def from_pretrained(cls, model):
            seen["loads"].append(model)
            return Extractor()

    monkeypatch.setitem(sys.modules, "gliner2", types.SimpleNamespace(AutoExtractor=AutoExtractor))
    monkeypatch.setitem(
        sys.modules, "torch", types.SimpleNamespace(set_num_threads=lambda n: seen.update(t=n))
    )
    return seen


def test_rules_or_entities_with_the_measured_defaults(fake):
    detector = GlinerEntitiesDetector()
    assert detector.threshold == 0.1 and detector.min_person_words == 2
    assert detector.entities == dict(DEFAULT_ENTITIES) and detector.person_label == "personne"
    assert not detector.loaded
    assert detector(EMAIL) is True
    assert fake["calls"] == []  # the rules matched: no model pass, model not loaded
    assert not detector.loaded
    assert detector(NAME) is True
    assert detector(FIRST_NAME) is False  # a single word is not a person name
    assert detector(CLEAN) is False
    assert detector("livrez au 12 rue des Lilas") is True
    assert fake["loads"] == ["fastino/GLiNER2.5-multi-Decide"]
    text, sent, threshold, confidence = fake["calls"][0]
    assert text == NAME and sent == dict(DEFAULT_ENTITIES) and threshold == 0.1 and confidence


def test_options(fake):
    detector = GlinerEntitiesDetector(
        model="m",
        threshold=0.3,
        min_person_words=1,
        entities={"nom": "nom d'une personne"},
        person_label="nom",
        threads=2,
    )
    assert fake["t"] == 2
    detector("x")
    assert fake["calls"][-1][1:3] == ({"nom": "nom d'une personne"}, 0.3)
    assert fake["loads"] == ["m"]
    no_filter = GlinerEntitiesDetector(person_label=None, shared=False)
    assert no_filter(FIRST_NAME) is True
    assert no_filter.entities_found(FIRST_NAME) == [("personne", "Alexa", 0.4)]


def test_models_are_shared_and_loaded_once(fake):
    first, second = GlinerEntitiesDetector(), GlinerEntitiesDetector(threshold=0.2)
    first.load()
    second(CLEAN)
    assert fake["loads"] == ["fastino/GLiNER2.5-multi-Decide"] and second.loaded


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"backend": "onnx"}, "no entity \\(span\\) head"),
        ({"backend": "tf"}, "'torch' expected"),
        ({"threshold": 0}, "threshold"),
        ({"threshold": 1.5}, "threshold"),
        ({"threshold": True}, "threshold"),
        ({"min_person_words": 0}, "min_person_words"),
        ({"threads": 0}, "threads"),
        ({"entities": {}}, "entities"),
        ({"entities": {"a": 3}}, "entities.a"),
        ({"entities": {"a (b)": "x"}}, "reserved"),
        ({"entities": {"nom": "x"}}, "person_label"),
        ({"model": ""}, "model"),
        ({"device": 3}, "device"),
        ({"colour": "red"}, "unknown key"),
    ],
)
def test_invalid_options_are_refused_without_loading(fake, options, message):
    with pytest.raises(ConfigError, match=message):
        build_entities_detector("pii_ner", options)
    assert fake["loads"] == []


def test_missing_extra(monkeypatch):
    monkeypatch.setitem(sys.modules, "gliner2", None)
    with pytest.raises(ConfigError, match=r"petri-decide\[gliner\]"):
        GlinerEntitiesDetector(name="pii_ner")


# -- configuration -----------------------------------------------------------------------


def config_with(spec, name="pii_ner", detectors=None):
    config = base_config()
    config["detectors"] = {name: spec}
    config["routing"]["detectors"] = detectors or ["pii", name]
    return config


def test_yaml_declaration_is_checked_at_load_time():
    loaded = load_config(config_with({"type": "gliner-entities", "options": {"threshold": 0.2}}))
    assert dict(loaded.detectors["pii_ner"]["options"]) == {"threshold": 0.2}
    assert loaded.detectors["pii_ner"]["type"] == "gliner-entities"


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        ({"type": "gliner-entities", "options": {"backend": "onnx"}}, "detectors.pii_ner"),
        ({"type": "regex"}, "unknown"),
        ({"type": "gliner-entities", "class": "m:C"}, "cannot be combined"),
        ({"type": "gliner-entities", "options": []}, "options"),
        ({"type": "gliner-entities", "options": {"seuil": 1}}, "unknown key"),
    ],
)
def test_yaml_errors(spec, message):
    with pytest.raises(ConfigError, match=message):
        load_config(config_with(spec))


def test_orchestrator_uses_it_and_falls_back_on_a_flag(fake):
    config = config_with({"type": "gliner-entities"})
    config["routing"]["constraints"] = [{"when": "pii_ner", "forbid": ["auto"]}]
    orchestrator = Orchestrator(
        config, router=FixedRouter({"auto": 0.9, "manuel": 0.1}), require_verified=False
    )
    flagged = orchestrator.decide(NAME)
    assert flagged.flags == ("pii_ner",) and flagged.transition == "to_review"
    assert orchestrator.decide(CLEAN).label == "auto"


def test_it_can_replace_the_builtin_pii(fake):
    config = config_with({"type": "gliner-entities"}, name="pii", detectors=["pii"])
    orchestrator = Orchestrator(
        config, router=FixedRouter({"auto": 0.9, "manuel": 0.1}), require_verified=False
    )
    assert orchestrator.decide(NAME).flags == ("pii",)
    assert orchestrator.decide(EMAIL).flags == ("pii",)  # rules still run


def test_a_model_failure_during_a_run_falls_back(fake, monkeypatch):
    config = config_with({"type": "gliner-entities"})
    orchestrator = Orchestrator(
        config, router=FixedRouter({"auto": 0.9, "manuel": 0.1}), require_verified=False
    )
    detector = orchestrator.gates["tri"].detectors["pii_ner"]

    def broken(text):
        raise RuntimeError("model crashed")

    monkeypatch.setattr(detector, "entities_found", broken)
    result = orchestrator.run(CLEAN)
    assert result.decisions[0].reason == "router_error"


# -- doctor --------------------------------------------------------------------------------


def test_doctor_reports_and_loads_it(fake, tmp_path, monkeypatch):
    from petri_decide import doctor

    monkeypatch.setattr(doctor, "_missing_modules", lambda extra: [])  # fake gliner2
    path = tmp_path / "w.yaml"
    path.write_text(
        yaml.safe_dump(config_with({"type": "gliner-entities"}), allow_unicode=True),
        encoding="utf-8",
    )
    report = diagnose(path)
    infos = [c for c in report.checks if c.name == "détecteur pii_ner"]
    assert infos and infos[0].status == "info" and "gliner-entities" in infos[0].message
    assert fake["loads"] == []  # not loaded (and no control example run) without --load-models
    loaded = diagnose(path, load_models=True)
    assert any(c.message == "gliner-entities model loaded" for c in loaded.checks)
    assert fake["loads"]
    out = io.StringIO()
    assert main(["doctor", str(path), "--json"], out=out, err=io.StringIO()) in (0, 1)
    assert "gliner-entities" in json.loads(out.getvalue())["checks"].__repr__()
