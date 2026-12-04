"""0.5.0, GUIDE point 5: INT8 warning and fp32 vs INT8 comparison (doctor)."""

from __future__ import annotations

import importlib.util
import io
import json
import logging
import sys
from pathlib import Path

import pytest
import yaml

from helpers import TEMPLATE
from petri_decide import GlinerOnnxRouter
from petri_decide.cli import main
from petri_decide.doctor import diagnose
from petri_decide.routing import gliner
from petri_decide.routing.gliner import is_quantized

# A skipif mark rather than a module-level importorskip (Tests T3-3): each test is then
# reported as skipped, and the progress line agrees with the summary.
_MISSING = [m for m in ("onnxruntime", "tokenizers") if importlib.util.find_spec(m) is None]
pytestmark = pytest.mark.skipif(bool(_MISSING), reason=f"not installed: {_MISSING}")

RUNTIME = """
class Task:
    def __init__(self, name, labels, instruction=None, exclusive=True, examples=None):
        self.name, self.labels = name, list(labels)

class GlinerOnnx:
    def __init__(self, model, tokenizer, threads=None):
        self.int8 = "int8" in model.replace("\\\\", "/").rsplit("/", 1)[-1]
    def probabilities(self, text, tasks):
        t = tasks[0]
        if self.int8 and DIVERGE:
            best = t.labels[-1]
        else:
            best = t.labels[1] if "Compare" in text else t.labels[0]
        rest = 0.2 / (len(t.labels) - 1)
        return {t.name: {n: 0.8 if n == best else rest for n in t.labels}}
"""


@pytest.fixture(autouse=True)
def _fresh_cache():
    gliner.clear_shared_models()
    yield
    gliner.clear_shared_models()
    for name in [n for n in sys.modules if n.startswith("petri_decide_gliner_onnx")]:
        del sys.modules[name]


def _export(path: Path, diverge: bool = True, int8: bool = True) -> Path:
    path.mkdir()
    (path / "gliner_onnx.py").write_text(f"DIVERGE = {diverge}\n{RUNTIME}", encoding="utf-8")
    (path / "model.onnx").write_bytes(b"")
    if int8:
        (path / "model_int8.onnx").write_bytes(b"")
    (path / "tokenizer.json").write_text("{}", encoding="utf-8")
    return path


def _workflow(tmp_path: Path, export: Path, examples: bool = True, **router) -> Path:
    cfg = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
    cfg["routing"]["router"] = {"type": "gliner-onnx", "export_dir": str(export), **router}
    if not examples:
        cfg["routing"].pop("examples")
    path = tmp_path / "w.yaml"
    path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    return path


def _router_checks(report):
    return [(c.status, c.message) for c in report.checks if c.name == "router tri"]


def _compare(report):
    return [(s, m) for s, m in _router_checks(report) if m.startswith("compare-quantized")]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("model_int8.onnx", True),
        ("MODEL_INT8.onnx", True),
        ("sub/model_int8.onnx", True),
        ("model.onnx", False),
        ("int8/model.onnx", False),
    ],
)
def test_is_quantized(name, expected):
    assert is_quantized(name) is expected


def test_doctor_warns_on_an_int8_model_file(tmp_path):
    export = _export(tmp_path / "e")
    report = diagnose(_workflow(tmp_path, export, model_file="model_int8.onnx"))
    warnings = [m for s, m in _router_checks(report) if s == "warn" and "INT8" in m]
    assert len(warnings) == 1 and "35.6 %" in warnings[0] and "--compare-quantized" in warnings[0]
    clean = diagnose(_workflow(tmp_path, export))
    assert not [m for _, m in _router_checks(clean) if "INT8" in m]


def test_router_logs_a_warning_on_int8(tmp_path, caplog):
    export = _export(tmp_path / "e")
    with caplog.at_level(logging.WARNING, logger="petri_decide"):
        GlinerOnnxRouter(export, model_file="model_int8.onnx")
    assert any("INT8" in r.getMessage() for r in caplog.records)
    caplog.clear()
    # Pinned export (third round of 0.5.1, Tests T3-2): no supply-chain warning either,
    # so a fp32 model must log nothing at all.
    pinned = {"gliner_onnx.py": gliner.file_sha256(export / "gliner_onnx.py")}
    with caplog.at_level(logging.DEBUG, logger="petri_decide"):
        GlinerOnnxRouter(export, sha256=pinned)
    assert not caplog.records


def test_compare_on_a_fp32_config_warns_on_disagreement(tmp_path):
    export = _export(tmp_path / "e")
    report = diagnose(_workflow(tmp_path, export), compare_quantized=True)
    ((status, message),) = _compare(report)
    assert status == "warn"
    assert "model_int8.onnx vs model.onnx on 3 example(s): same best label 0/3" in message
    assert "largest probability gap 0.700" in message
    assert report.ok


def test_compare_on_an_int8_config_is_an_error(tmp_path):
    export = _export(tmp_path / "e")
    path = _workflow(tmp_path, export, model_file="model_int8.onnx")
    report = diagnose(path, compare_quantized=True)
    ((status, message),) = _compare(report)
    assert status == "error" and "use model_file: model.onnx" in message, message
    assert not report.ok


def test_compare_agreement_is_ok(tmp_path):
    export = _export(tmp_path / "e", diverge=False)
    report = diagnose(_workflow(tmp_path, export), compare_quantized=True)
    ((status, message),) = _compare(report)
    assert status == "ok" and "same best label 3/3" in message and "gap 0.000" in message


def test_compare_without_int8_file_or_examples(tmp_path):
    export = _export(tmp_path / "e", int8=False)
    report = diagnose(_workflow(tmp_path, export), compare_quantized=True)
    ((status, message),) = _compare(report)
    assert status == "warn" and "model_int8.onnx" in message
    other = tmp_path / "o"
    other.mkdir()
    report = diagnose(
        _workflow(other, _export(other / "e"), examples=False), compare_quantized=True
    )
    ((status, message),) = _compare(report)
    assert status == "info" and "no examples" in message


def test_cli_doctor_compare_quantized(tmp_path):
    export = _export(tmp_path / "e")
    out, err = io.StringIO(), io.StringIO()
    code = main(
        ["doctor", str(_workflow(tmp_path, export)), "--compare-quantized", "--json"],
        out=out,
        err=err,
    )
    payload = json.loads(out.getvalue())
    assert code == 0
    assert any(c["message"].startswith("compare-quantized") for c in payload["checks"])
