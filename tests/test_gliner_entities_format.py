"""TP-6: ``gliner-entities`` explains a model that is not in the GLiNER2 format.

Measured in the nvidia/gliner-PII study (petri-decide 0.6.0): a GLiNER v1 model surfaced
as a raw ``FileNotFoundError: .../config.json`` (local directory) or
``RemoteEntryNotFoundError: 404`` (Hub identifier), with no hint about the cause.
"""

from __future__ import annotations

import sys
import types

import pytest

from petri_decide import ConfigError
from petri_decide.routing import gliner
from petri_decide.routing.entities import GlinerEntitiesDetector


class RemoteEntryNotFoundError(Exception):
    """Same name as huggingface_hub's error for a missing file in a repository."""


@pytest.fixture(autouse=True)
def _fresh_cache():
    gliner.clear_shared_models()
    yield
    gliner.clear_shared_models()


def install(monkeypatch, error):
    def from_pretrained(model, **options):
        raise error

    auto = types.SimpleNamespace(from_pretrained=from_pretrained)
    monkeypatch.setitem(sys.modules, "gliner2", types.SimpleNamespace(AutoExtractor=auto))


def test_a_local_gliner_v1_directory_is_named(monkeypatch, tmp_path):
    (tmp_path / "gliner_config.json").write_text("{}", encoding="utf-8")
    install(monkeypatch, FileNotFoundError(str(tmp_path / "config.json")))
    detector = GlinerEntitiesDetector(model=str(tmp_path), name="pii_ner")
    with pytest.raises(
        ConfigError,
        match=r"detectors\.pii_ner: .* is a GLiNER \(v1\) model .*gliner_config\.json.*token-pii",
    ):
        detector.load()


def test_a_hub_model_without_the_gliner2_files_is_explained(monkeypatch):
    install(monkeypatch, RemoteEntryNotFoundError("404 Client Error: config.json"))
    detector = GlinerEntitiesDetector(model="nvidia/gliner-PII", revision="a" * 40)
    with pytest.raises(
        ConfigError,
        match=r"cannot load nvidia/gliner-PII as a GLiNER2 model \(RemoteEntryNotFoundError: 404.*GLiNER v1",
    ):
        detector("Jean Dupont habite ici")


def test_other_loading_errors_are_not_disguised(monkeypatch):
    install(monkeypatch, RuntimeError("out of memory"))
    with pytest.raises(RuntimeError, match="out of memory"):
        GlinerEntitiesDetector(revision="a" * 40).load()
