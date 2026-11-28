"""0.5.1, SecOps E3: model supply chain (transformers bound, pinned revisions, ONNX hashes).

Red on 0.5.0: ``transformers<5`` excluded every fixed version, GLiNER had no ``revision``
option, the export's ``gliner_onnx.py`` was executed without any integrity check, and
``describe()`` of an ONNX router was the same for two different exports.
"""

from __future__ import annotations

import hashlib
import sys
import tomllib
import types
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement

from helpers import TEMPLATE
from petri_decide import (
    ConfigError,
    GlinerEntitiesDetector,
    GlinerOnnxRouter,
    GlinerRouter,
    Orchestrator,
)
from petri_decide.config.loader import load_config
from petri_decide.doctor import diagnose
from petri_decide.routing import gliner
from petri_decide.routing.factory import build_router

ROOT = Path(__file__).resolve().parents[1]
SHA = "36e46e4c94b7307e8bd59b23b6dfa36519a23269"

RUNTIME = """
import pathlib
pathlib.Path(__file__).with_name("executed.txt").write_text("yes")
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
def loads(monkeypatch):
    """Fake gliner2: records the arguments of every ``from_pretrained``."""
    seen: list[tuple[str, dict]] = []

    class Model:
        def eval(self):
            return self

    class Classifier:
        @classmethod
        def from_pretrained(cls, model, **kwargs):
            seen.append((model, kwargs))
            return Model()

    class AutoExtractor:
        @classmethod
        def from_pretrained(cls, model, **kwargs):
            seen.append((model, kwargs))
            return Model()

    classification = types.SimpleNamespace(Classifier=Classifier, ClassificationSchema=object)
    monkeypatch.setitem(sys.modules, "gliner2.classification", classification)
    monkeypatch.setitem(sys.modules, "gliner2", types.SimpleNamespace(AutoExtractor=AutoExtractor))
    return seen


def _export(path: Path) -> Path:
    path.mkdir()
    (path / "gliner_onnx.py").write_text(RUNTIME, encoding="utf-8")
    (path / "model.onnx").write_bytes(b"onnx-bytes")
    (path / "tokenizer.json").write_text("{}", encoding="utf-8")
    return path


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# -- transformers bound ------------------------------------------------------------------


def test_gliner_extra_excludes_the_vulnerable_transformers():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extra = [Requirement(r) for r in project["project"]["optional-dependencies"]["gliner"]]
    transformers = next(r for r in extra if r.name == "transformers")
    # 4.57.6: last 4.x (PYSEC-2026-2288/2289/2290/3929); 5.10.0: last fix version listed.
    assert not transformers.specifier.contains("4.57.6")
    assert not transformers.specifier.contains("5.5.0")
    assert transformers.specifier.contains("5.10.0")
    gliner2 = next(r for r in extra if r.name == "gliner2")
    assert not gliner2.specifier.contains("2.1.0")  # gliner2 < 2.2 caps transformers < 5


# -- pinned GLiNER revision ----------------------------------------------------------------


def test_gliner_router_passes_the_revision(loads):
    router = GlinerRouter("org/model", revision=SHA)
    router.load()
    assert loads == [("org/model", {"device": "cpu", "revision": SHA})]
    assert router.describe()["revision"] == SHA


def test_gliner_router_without_revision_is_unchanged(loads):
    GlinerRouter("org/model").load()
    assert loads == [("org/model", {"device": "cpu"})]


def test_revisions_are_not_shared(loads):
    GlinerRouter("org/model", revision=SHA).load()
    GlinerRouter("org/model", revision="a" * 40).load()
    assert len(loads) == 2


def test_entities_detector_passes_the_revision(loads):
    detector = GlinerEntitiesDetector(model="org/model", revision=SHA)
    detector.load()
    assert loads == [("org/model", {"revision": SHA})]


@pytest.mark.parametrize("value", ["", 3, "main branch"])
def test_invalid_revision_is_refused(loads, value):
    with pytest.raises(ConfigError, match="revision"):
        GlinerRouter("org/model", revision=value)


def test_yaml_revision_for_the_router_and_the_detector(loads, tmp_path):
    cfg = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
    point = cfg["routing"]
    point["router"] = {"type": "gliner", "model": "org/model", "revision": SHA}
    cfg["detectors"] = {
        "ent": {"type": "gliner-entities", "options": {"model": "org/m2", "revision": SHA}}
    }
    point["detectors"] = ["pii", "ent"]
    loaded = load_config(cfg)
    router = build_router(loaded.points[0], tmp_path)
    assert router.describe()["revision"] == SHA
    orch = Orchestrator(cfg, router=router, audit_key_env=None)
    orch.gates["tri"].detectors["ent"].load()
    assert ("org/m2", {"revision": SHA}) in loads


# -- ONNX export integrity ------------------------------------------------------------------


def test_onnx_runtime_with_a_wrong_hash_is_not_executed(tmp_path):
    export = _export(tmp_path / "e")
    with pytest.raises(ConfigError, match="gliner_onnx.py does not match its sha256"):
        GlinerOnnxRouter(export, sha256={"gliner_onnx.py": "0" * 64})
    assert not (export / "executed.txt").exists()


def test_onnx_model_with_a_wrong_hash_is_refused(tmp_path):
    export = _export(tmp_path / "e")
    with pytest.raises(ConfigError, match="model.onnx does not match its sha256"):
        GlinerOnnxRouter(
            export,
            sha256={"gliner_onnx.py": _sha(export / "gliner_onnx.py"), "model.onnx": "1" * 64},
        )


def test_onnx_export_with_the_right_hashes_loads(tmp_path):
    export = _export(tmp_path / "e")
    hashes = {name: _sha(export / name) for name in ("gliner_onnx.py", "model.onnx")}
    router = GlinerOnnxRouter(export, sha256=hashes)
    assert router.describe()["sha256"]["gliner_onnx.py"] == hashes["gliner_onnx.py"]


@pytest.mark.parametrize(
    ("hashes", "message"),
    [({"other.py": "0" * 64}, "unknown file"), ({"gliner_onnx.py": "xyz"}, "64 hexadecimal")],
)
def test_invalid_hash_options_are_refused(tmp_path, hashes, message):
    export = _export(tmp_path / "e")
    with pytest.raises(ConfigError, match=message):
        GlinerOnnxRouter(export, sha256=hashes)
    assert not (export / "executed.txt").exists()


def test_yaml_sha256_for_onnx(tmp_path):
    export = _export(tmp_path / "e")
    cfg = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
    cfg["routing"]["router"] = {
        "type": "gliner-onnx",
        "export_dir": str(export),
        "sha256": {"gliner_onnx.py": "0" * 64},
    }
    with pytest.raises(ConfigError, match="gliner_onnx.py does not match its sha256"):
        Orchestrator(cfg, audit_key_env=None)
    assert not (export / "executed.txt").exists()


def test_onnx_provenance_tells_two_exports_apart(tmp_path):
    first, second = _export(tmp_path / "a"), _export(tmp_path / "b")
    (second / "gliner_onnx.py").write_text(RUNTIME + "\n# other\n", encoding="utf-8")
    one = GlinerOnnxRouter(first, threads=2, task="intent").describe()
    two = GlinerOnnxRouter(second).describe()
    assert one != two
    assert one["runtime_sha256"] == _sha(first / "gliner_onnx.py")
    assert one["task"] == "intent" and one["threads"] == 2
    assert "default_instruction" in one and "examples" in one


# -- doctor --------------------------------------------------------------------------------


def _workflow(tmp_path: Path, router: dict, detectors: dict | None = None) -> Path:
    cfg = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
    cfg["routing"]["router"] = router
    if detectors:
        cfg["detectors"] = detectors
        cfg["routing"]["detectors"] = ["pii", *detectors]
    path = tmp_path / "w.yaml"
    path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    return path


def _supply(report):
    return [(c.status, c.message) for c in report.checks if c.name.startswith("supply chain")]


def test_doctor_warns_on_unpinned_gliner_models(tmp_path):
    path = _workflow(
        tmp_path,
        {"type": "gliner", "model": "org/model"},
        {"ent": {"type": "gliner-entities", "options": {"model": "org/m2", "revision": "main"}}},
    )
    found = _supply(diagnose(path))
    assert any(s == "warn" and "org/model" in m and "revision" in m for s, m in found), found
    assert any(s == "warn" and "ent" in m and "main" in m for s, m in found), found


def test_doctor_accepts_pinned_gliner_models(tmp_path):
    path = _workflow(tmp_path, {"type": "gliner", "model": "org/model", "revision": SHA})
    found = _supply(diagnose(path))
    assert not any(s == "warn" for s, _ in found), found


def test_doctor_warns_on_onnx_export_without_hash(tmp_path):
    export = _export(tmp_path / "e")
    found = _supply(
        diagnose(_workflow(tmp_path, {"type": "gliner-onnx", "export_dir": str(export)}))
    )
    assert any(s == "warn" and "sha256" in m for s, m in found), found


def test_doctor_warns_on_a_vulnerable_transformers(monkeypatch):
    from petri_decide import doctor

    monkeypatch.setattr(doctor, "_dist_version", lambda name: "4.57.6")
    found = _supply(diagnose())
    assert any(s == "warn" and "transformers 4.57.6" in m for s, m in found), found
