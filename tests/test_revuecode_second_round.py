"""Second round of 0.6.0: RevueCode counter-review findings RC-N1 to RC-N5.

* RC-N1: the calibration context must not depend on the absolute export path or on the
  device (a bit-identical export copied elsewhere keeps its calibration);
* RC-N2: a calibration without context (``conformal@1``) is written or loaded with a
  warning;
* RC-N3: ``recommend_tau`` on rows without ``routed`` raises instead of returning
  ``None`` silently;
* RC-N4: the 11 constants re-exported in 0.5.0 are importable again (deprecated);
* RC-N5: ``decide()`` without audit key exposes no unsalted SHA-256.
"""

from __future__ import annotations

import importlib
import shutil
import sys
import types
import warnings
from pathlib import Path

import pytest

from helpers import EXAMPLES, TEMPLATE, load_yaml
from petri_decide import Orchestrator
from petri_decide.routing import (
    ConformalCalibration,
    DecisionGate,
    DecisionPoint,
    LabelSpec,
    calibrate_conformal,
    fit_conformal,
    gliner,
    load_labeled,
)
from petri_decide.routing.calibration import TauRow, recommend_tau

RUNTIME = """
class Task:
    def __init__(self, name, labels, instruction=None, examples=None):
        self.name, self.labels = name, labels
class GlinerOnnx:
    def __init__(self, model, tokenizer, threads=None):
        pass
    def probabilities(self, text, tasks):
        labels = tasks[0].labels
        return {tasks[0].name: {n: (0.7 if i == 0 else 0.3 / (len(labels) - 1))
                                for i, n in enumerate(labels)}}
"""


@pytest.fixture(autouse=True)
def _quiet_and_fresh():
    gliner.clear_shared_models()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)  # unpinned test exports (E3)
        yield
    gliner.clear_shared_models()
    for name in [n for n in sys.modules if n.startswith("petri_decide_gliner_onnx")]:
        del sys.modules[name]


def _export(path: Path, model: bytes = b"onnx-bytes") -> Path:
    path.mkdir(parents=True)
    (path / "gliner_onnx.py").write_text(RUNTIME, encoding="utf-8")
    (path / "model.onnx").write_bytes(model)
    (path / "tokenizer.json").write_text("{}", encoding="utf-8")
    return path


def _onnx_config(export_dir: str) -> dict:
    raw = load_yaml(TEMPLATE)
    raw["routing"]["router"] = {"type": "gliner-onnx", "export_dir": export_dir}
    return raw


# -- RC-N1 -----------------------------------------------------------------------------


def test_export_copied_elsewhere_keeps_the_same_context(tmp_path):
    dev = _export(tmp_path / "dev" / "export")
    prod = tmp_path / "prod" / "export"
    shutil.copytree(dev, prod)
    one = Orchestrator(_onnx_config(str(dev)), audit_key_env=None).gates["tri"]
    two = Orchestrator(_onnx_config(str(prod)), audit_key_env=None).gates["tri"]
    assert one.routing_context == two.routing_context


def test_calibration_made_in_dev_loads_in_prod(tmp_path):
    dev = _export(tmp_path / "dev" / "export")
    prod = tmp_path / "prod" / "export"
    shutil.copytree(dev, prod)
    gate = Orchestrator(_onnx_config(str(dev)), audit_key_env=None).gates["tri"]
    calibration = calibrate_conformal(gate, load_labeled(EXAMPLES / "labeled.jsonl"), alpha=0.2)
    path = tmp_path / "tri.conformal.json"
    calibration.save(path)
    raw = _onnx_config(str(prod))
    raw["routing"]["conformal"] = str(path)
    Orchestrator(raw, audit_key_env=None)  # no ConfigError (stale context)


def test_relative_export_dir_does_not_change_the_context(tmp_path):
    for project in ("a", "b"):
        _export(tmp_path / project / "export")
    contexts = set()
    for project in ("a", "b"):
        raw = _onnx_config("export")
        path = tmp_path / project / "workflow.yaml"
        import yaml

        path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
        contexts.add(Orchestrator(path, audit_key_env=None).gates["tri"].routing_context)
    assert len(contexts) == 1


def test_a_different_model_of_the_same_size_changes_the_context(tmp_path):
    one = _export(tmp_path / "one", model=b"onnx-bytes")
    two = _export(tmp_path / "two", model=b"ONNX-BYTES")
    first = Orchestrator(_onnx_config(str(one)), audit_key_env=None).gates["tri"]
    second = Orchestrator(_onnx_config(str(two)), audit_key_env=None).gates["tri"]
    assert first.routing_context != second.routing_context


def test_device_does_not_change_the_context(monkeypatch):
    class Loader:
        @classmethod
        def from_pretrained(cls, model, **kwargs):
            return types.SimpleNamespace(eval=lambda: None)

    classification = types.SimpleNamespace(Classifier=Loader, ClassificationSchema=object)
    monkeypatch.setitem(sys.modules, "gliner2.classification", classification)
    contexts = set()
    for device in ("cpu", "cuda"):
        raw = load_yaml(TEMPLATE)
        raw["routing"]["router"] = {"type": "gliner", "model": "org/m", "device": device}
        contexts.add(Orchestrator(raw, audit_key_env=None).gates["tri"].routing_context)
    assert len(contexts) == 1


# -- RC-N2 -----------------------------------------------------------------------------

LABELS = ("a", "b")
SAMPLES = [({"a": 0.8, "b": 0.2}, "a"), ({"a": 0.3, "b": 0.7}, "b")] * 10


def test_fit_conformal_without_context_warns():
    with pytest.warns(UserWarning, match="routing context"):
        fit_conformal(SAMPLES, LABELS, alpha=0.2)


def test_fit_conformal_with_context_does_not_warn():
    with warnings.catch_warnings():
        warnings.simplefilter("error", UserWarning)
        fit_conformal(SAMPLES, LABELS, alpha=0.2, context="sha256:" + "0" * 64)


def test_loading_a_calibration_without_context_warns(tmp_path):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        calibration = fit_conformal(SAMPLES, LABELS, alpha=0.2)
    path = tmp_path / "c.json"
    calibration.save(path)
    with pytest.warns(UserWarning, match="routing context"):
        ConformalCalibration.load(path)


# -- RC-N3 -----------------------------------------------------------------------------

ROWS_050 = [TauRow(0.5, 0.8, 0.95, 0.2), TauRow(0.7, 0.5, 0.97, 0.5)]  # no routed (0.5.0)


def test_recommend_tau_without_routed_raises_in_conservative_mode():
    with pytest.raises(ValueError, match="routed"):
        recommend_tau(ROWS_050, 0.9)


def test_recommend_tau_without_routed_keeps_the_050_rule_when_not_conservative():
    assert recommend_tau(ROWS_050, 0.9, conservative=False) == ROWS_050[0]


# -- RC-N4 -----------------------------------------------------------------------------

REMOVED = {
    "petri_decide.orchestrator": [
        "BUILTIN_DETECTORS",
        "DEFAULT_REVIEWER",
        "EXECUTION_FAILED",
        "EXECUTION_STARTED",
        "FIRED",
        "HOOK_FAILED",
        "HUMAN_REVIEW",
    ],
    "petri_decide.config.loader": [
        "DEFAULT_MAX_CHARS",
        "DEFAULT_REVIEWER",
        "FALLBACK",
        "GLINER_MAX_CHARS",
    ],
}


@pytest.mark.parametrize(
    ("module", "name"), [(m, n) for m, names in REMOVED.items() for n in names]
)
def test_constants_of_050_are_importable_again_with_a_deprecation(module, name):
    imported = importlib.import_module(module)
    with pytest.warns(DeprecationWarning, match=name):
        value = getattr(imported, name)
    assert value is not None


# -- RC-N5 -----------------------------------------------------------------------------


class Fixed:
    def probabilities(self, text, labels, instruction):
        return {"cloud": 0.9, "local": 0.1}


def test_gate_decide_without_hash_exposes_no_plain_sha256():
    point = DecisionPoint(
        name="p",
        source="s",
        labels=(LabelSpec("cloud", "t_cloud"), LabelSpec("local", "t_local")),
        fallback="fb",
        detectors=(),
    )
    decision = DecisionGate(point, Fixed(), {}).decide("06 12 34 56 78")
    assert not decision.content_hash.startswith("sha256:")
    assert "sha256:" not in str(decision.to_dict())


def test_orchestrator_decide_without_key_exposes_no_plain_sha256():
    decision = Orchestrator(TEMPLATE, audit_key_env=None).decide("Résume ce paragraphe.")
    assert decision.content_hash == ""
    assert "sha256:" not in str(decision.to_dict())


def test_orchestrator_decide_with_a_key_gives_an_hmac():
    import secrets

    orch = Orchestrator(TEMPLATE, audit_key=secrets.token_urlsafe(32))
    assert orch.decide("Résume ce paragraphe.").content_hash.startswith("hmac-sha256:")
