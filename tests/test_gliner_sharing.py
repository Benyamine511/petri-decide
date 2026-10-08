"""Phase 4 : routeurs GLiNER chargés à la demande et partagés entre orchestrateurs.

Avant 0.4 : chaque ``GlinerOnnxRouter`` / ``GlinerRouter`` chargeait son modèle à la
construction (environ 24 s pour l'export ONNX multi), même pour ``verify --no-smoke``,
et deux orchestrateurs sur la même configuration le chargeaient deux fois. Un export
incomplet (``model.onnx`` absent) n'était détecté qu'au chargement.
"""

from __future__ import annotations

import sys
import threading
import types

import pytest

from petri_decide import ConfigError, GlinerOnnxRouter, GlinerRouter, LabelSpec
from petri_decide.routing import gliner

LABELS = (LabelSpec("a", "ta"), LabelSpec("b", "tb"))

RUNTIME = """
import pathlib
COUNTER = pathlib.Path(__file__).with_name("instances.txt")
class Task:
    def __init__(self, name, labels, instruction):
        self.name, self.labels = name, labels
class GlinerOnnx:
    def __init__(self, model, tokenizer):
        COUNTER.write_text(COUNTER.read_text() + "x" if COUNTER.exists() else "x")
        self.model = model
    def probabilities(self, text, tasks):
        return {tasks[0].name: {n: 0.5 for n in tasks[0].labels}}
"""


@pytest.fixture(autouse=True)
def _fresh_cache():
    gliner.clear_shared_models()
    yield
    gliner.clear_shared_models()


def make_export(path, *files):
    path.mkdir(exist_ok=True)
    (path / "gliner_onnx.py").write_text(RUNTIME, encoding="utf-8")
    for name in files or ("model.onnx", "tokenizer.json"):
        (path / name).write_bytes(b"")
    return path


def instances(path):
    counter = path / "instances.txt"
    return len(counter.read_text()) if counter.exists() else 0


def test_onnx_model_is_loaded_on_first_use_only(tmp_path):
    export = make_export(tmp_path / "e")
    router = GlinerOnnxRouter(export)
    assert instances(export) == 0 and not router.loaded
    assert router.probabilities("x", LABELS, "") == {"a": 0.5, "b": 0.5}
    router.probabilities("y", LABELS, "")
    assert instances(export) == 1 and router.loaded


def test_onnx_model_is_shared_between_routers(tmp_path):
    export = make_export(tmp_path / "e", "model.onnx", "model_int8.onnx", "tokenizer.json")
    first, second = GlinerOnnxRouter(export), GlinerOnnxRouter(export)
    first.load()
    assert second.loaded  # même export, même fichier : même instance
    second.probabilities("x", LABELS, "")
    assert instances(export) == 1
    GlinerOnnxRouter(export, model_file="model_int8.onnx").load()  # autre fichier
    GlinerOnnxRouter(export, shared=False).load()  # instance propre
    assert instances(export) == 3


def test_concurrent_first_use_loads_once(tmp_path):
    export = make_export(tmp_path / "e")
    routers = [GlinerOnnxRouter(export) for _ in range(8)]
    threads = [threading.Thread(target=r.probabilities, args=("x", LABELS, "")) for r in routers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert instances(export) == 1


@pytest.mark.parametrize("missing", ["model.onnx", "tokenizer.json"])
def test_incomplete_export_is_reported_at_construction(tmp_path, missing):
    present = [n for n in ("model.onnx", "tokenizer.json") if n != missing]
    export = make_export(tmp_path / "e", *present)
    with pytest.raises(ConfigError, match=rf"{missing.replace('.', '[.]')} introuvable"):
        GlinerOnnxRouter(export)


def test_shared_between_two_orchestrators(tmp_path):
    from helpers import TEMPLATE, load_yaml
    from petri_decide import Orchestrator

    export = make_export(tmp_path / "e")
    config = load_yaml(TEMPLATE)
    config["routing"]["router"] = {"type": "gliner-onnx", "export_dir": str(export)}
    first, second = Orchestrator(config), Orchestrator(config)
    assert instances(export) == 0  # rien de chargé à la construction
    first.run("Compare A et B.")
    second.run("Résume ce texte.")
    assert instances(export) == 1


def test_torch_router_is_lazy_and_shared(monkeypatch):
    loads = []

    class Classifier:
        @classmethod
        def from_pretrained(cls, repo, *, device=None):
            loads.append((repo, device))
            return cls()

        def eval(self):
            return self

    module = types.SimpleNamespace(Classifier=Classifier, ClassificationSchema=object)
    monkeypatch.setitem(sys.modules, "gliner2.classification", module)
    first, second = GlinerRouter(), GlinerRouter()
    assert loads == [] and not first.loaded
    first.load()
    assert second.loaded and loads == [("fastino/GLiNER2.5-multi-Decide", "cpu")]
    GlinerRouter(device="cuda").load()
    assert len(loads) == 2
