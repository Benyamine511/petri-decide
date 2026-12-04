"""Second round of 0.6.0 (SecOps E3): unpinned models are warned by default.

In the first round of 0.6.0 ``revision`` (GLiNER) and ``sha256`` (ONNX export) were optional and only
``petri-decide doctor`` mentioned their absence. Now the router or detector warns when
it is built (:class:`SupplyChainWarning`, also logged) and ``verify()`` lists it.
"""

from __future__ import annotations

import hashlib
import sys
import types
import warnings
from pathlib import Path

import pytest
import yaml

from helpers import TEMPLATE
from petri_decide import (
    GlinerEntitiesDetector,
    GlinerOnnxRouter,
    GlinerRouter,
    Orchestrator,
    errors,
)
from petri_decide.routing import gliner

SHA = "36e46e4c94b7307e8bd59b23b6dfa36519a23269"
# getattr: each test fails on its own before the fix (no collection error).
SupplyChainWarning = getattr(errors, "SupplyChainWarning", type(None))

RUNTIME = """
class Task:
    def __init__(self, name, labels, instruction=None, examples=None):
        self.name, self.labels = name, labels
class GlinerOnnx:
    def __init__(self, model, tokenizer, threads=None):
        pass
    def probabilities(self, text, tasks):
        return {tasks[0].name: {n: 0.5 for n in tasks[0].labels}}
"""


@pytest.fixture(autouse=True)
def _fresh_cache():
    gliner.clear_shared_models()
    yield
    gliner.clear_shared_models()
    for name in [n for n in sys.modules if n.startswith("petri_decide_gliner_onnx")]:
        del sys.modules[name]


@pytest.fixture
def fake_gliner2(monkeypatch):
    class Model:
        def eval(self):
            return self

    class Loader:
        @classmethod
        def from_pretrained(cls, model, **kwargs):
            return Model()

    classification = types.SimpleNamespace(Classifier=Loader, ClassificationSchema=object)
    monkeypatch.setitem(sys.modules, "gliner2.classification", classification)
    monkeypatch.setitem(sys.modules, "gliner2", types.SimpleNamespace(AutoExtractor=Loader))


def _export(path: Path) -> Path:
    path.mkdir()
    (path / "gliner_onnx.py").write_text(RUNTIME, encoding="utf-8")
    (path / "model.onnx").write_bytes(b"onnx-bytes")
    (path / "tokenizer.json").write_text("{}", encoding="utf-8")
    return path


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_gliner_router_without_revision_warns(fake_gliner2):
    with pytest.warns(SupplyChainWarning, match="revision"):
        GlinerRouter("org/model")


def test_gliner_router_on_a_branch_warns(fake_gliner2):
    with pytest.warns(SupplyChainWarning, match="can move"):
        GlinerRouter("org/model", revision="main")


def test_pinned_gliner_router_does_not_warn(fake_gliner2):
    with warnings.catch_warnings():
        warnings.simplefilter("error", SupplyChainWarning)
        GlinerRouter("org/model", revision=SHA)


def test_entities_detector_without_revision_warns(fake_gliner2):
    with pytest.warns(SupplyChainWarning, match="revision"):
        GlinerEntitiesDetector(model="org/model")


def test_onnx_export_without_runtime_hash_warns(tmp_path):
    export = _export(tmp_path / "e")
    with pytest.warns(SupplyChainWarning, match="gliner_onnx.py"):
        GlinerOnnxRouter(export)


def test_onnx_export_with_runtime_hash_does_not_warn(tmp_path):
    export = _export(tmp_path / "e")
    with warnings.catch_warnings():
        warnings.simplefilter("error", SupplyChainWarning)
        GlinerOnnxRouter(export, sha256={"gliner_onnx.py": _sha(export / "gliner_onnx.py")})


def test_verify_lists_unpinned_models(tmp_path):
    export = _export(tmp_path / "e")
    cfg = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
    cfg["routing"]["router"] = {"type": "gliner-onnx", "export_dir": str(export)}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        orch = Orchestrator(cfg, audit_key_env=None)
    found = [w for w in orch.verify(smoke=False).warnings if "sha256" in w]
    assert found and "gliner_onnx.py" in found[0], orch.verify(smoke=False).warnings


def test_verify_is_quiet_for_a_pinned_export(tmp_path):
    export = _export(tmp_path / "e")
    cfg = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
    cfg["routing"]["router"] = {
        "type": "gliner-onnx",
        "export_dir": str(export),
        "sha256": {"gliner_onnx.py": _sha(export / "gliner_onnx.py")},
    }
    orch = Orchestrator(cfg, audit_key_env=None)
    assert not [w for w in orch.verify(smoke=False).warnings if "sha256" in w]
