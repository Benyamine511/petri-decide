"""0.5.0: GLiNER router options ``task``, ``default_instruction`` and ``threads`` (ONNX).

GUIDE (gliner-study) points 4, 10 and 11: the task name ``route`` was hard-coded, an empty
instruction gave two different prompts (``gliner``: none, ``gliner-onnx``:
``Which label fits?``), and ``gliner-onnx`` had no way to limit onnxruntime's threads.
Defaults are unchanged; each option is explicit.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

from helpers import TEMPLATE
from petri_decide import ConfigError, GlinerOnnxRouter, GlinerRouter, LabelSpec
from petri_decide.doctor import diagnose
from petri_decide.routing import DecisionPoint, build_router, gliner
from test_routers import _fake_gliner

LABELS = (LabelSpec("simple", "t1"), LabelSpec("complexe", "t2"))

RUNTIME = """
SEEN = {"tasks": [], "engines": []}

class Task:
    def __init__(self, name, labels, instruction=None, exclusive=True, examples=None):
        self.name, self.labels, self.instruction = name, labels, instruction

class GlinerOnnx:
    def __init__(self, model, tokenizer, threads=None):
        SEEN["engines"].append(threads)
    def probabilities(self, text, tasks):
        SEEN["tasks"].append(tasks[0])
        t = tasks[0]
        return {t.name: {n: 1.0 / len(t.labels) for n in t.labels}}
"""

RUNTIME_NO_THREADS = RUNTIME.replace(", threads=None", "").replace(
    'SEEN["engines"].append(threads)', "pass"
)


def _forget_runtime_modules() -> None:
    for name in [n for n in sys.modules if n.startswith("petri_decide_gliner_onnx")]:
        del sys.modules[name]


@pytest.fixture(autouse=True)
def _fresh_cache():
    # Before as well: another test file of the same worker may have loaded an export
    # runtime, and _seen() expects exactly one.
    gliner.clear_shared_models()
    _forget_runtime_modules()
    yield
    gliner.clear_shared_models()
    _forget_runtime_modules()


def _export(path: Path, runtime: str = RUNTIME) -> Path:
    path.mkdir()
    (path / "gliner_onnx.py").write_text(runtime, encoding="utf-8")
    (path / "model.onnx").write_bytes(b"")
    (path / "tokenizer.json").write_text("{}", encoding="utf-8")
    return path


def _seen() -> dict:
    (module,) = [m for n, m in sys.modules.items() if n.startswith("petri_decide_gliner_onnx")]
    return module.SEEN


# -- gliner (PyTorch) ------------------------------------------------------------------


def test_gliner_task_and_default_instruction(monkeypatch):
    seen: dict = {}
    _fake_gliner(monkeypatch, seen)
    router = GlinerRouter(task="intent", default_instruction="Which service?")
    router.probabilities("x", LABELS, "")
    assert seen["name"] == "intent" and seen["task"] == "intent"
    assert seen["instruction"] == "Which service?"
    router.probabilities("x", LABELS, "Own question?")
    assert seen["instruction"] == "Own question?"


def test_gliner_defaults_are_unchanged(monkeypatch):
    seen: dict = {}
    _fake_gliner(monkeypatch, seen)
    GlinerRouter().probabilities("x", LABELS, "")
    assert seen["name"] == "route" and seen["instruction"] is None


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"task": ""}, "task name"),
        ({"task": "two words"}, "task name"),
        ({"task": "a(b)"}, "task name"),
        ({"default_instruction": "Which (one)?"}, "reserved"),
        ({"default_instruction": "go [L] now"}, "reserved"),
    ],
)
def test_gliner_prompt_options_are_validated(monkeypatch, kwargs, message):
    _fake_gliner(monkeypatch, {})
    with pytest.raises(ConfigError, match=message):
        GlinerRouter(**kwargs)


# -- gliner-onnx -----------------------------------------------------------------------


def test_onnx_legacy_default_instruction(tmp_path):
    router = GlinerOnnxRouter(_export(tmp_path / "e"))
    router.probabilities("x", LABELS, "")
    task = _seen()["tasks"][-1]
    assert task.name == "route" and task.instruction == "Which label fits?"
    assert router.default_instruction == "Which label fits?"
    assert _seen()["engines"] == [None]  # threads not passed by default


def test_onnx_empty_default_instruction_matches_gliner(tmp_path):
    router = GlinerOnnxRouter(_export(tmp_path / "e"), default_instruction="")
    router.probabilities("x", LABELS, "")
    assert _seen()["tasks"][-1].instruction is None
    router.probabilities("x", LABELS, "Point question?")
    assert _seen()["tasks"][-1].instruction == "Point question?"


def test_onnx_legacy_instruction_argument_still_works(tmp_path):
    router = GlinerOnnxRouter(_export(tmp_path / "e"), instruction="Legacy?")
    assert router.default_instruction == "Legacy?"


def test_onnx_task_and_threads(tmp_path):
    router = GlinerOnnxRouter(_export(tmp_path / "e"), task="intent", threads=3)
    probabilities = router.probabilities("x", LABELS, "q")
    assert probabilities == pytest.approx({"simple": 0.5, "complexe": 0.5})
    assert _seen()["tasks"][-1].name == "intent"
    assert _seen()["engines"] == [3] and router.threads == 3


def test_onnx_threads_give_separate_sessions(tmp_path):
    export = _export(tmp_path / "e")
    a = GlinerOnnxRouter(export, threads=2).load()
    b = GlinerOnnxRouter(export, threads=2).load()
    c = GlinerOnnxRouter(export, threads=4).load()
    assert a._shared is b._shared and a._shared is not c._shared


def test_onnx_threads_refused_when_runtime_cannot(tmp_path):
    export = _export(tmp_path / "e", RUNTIME_NO_THREADS)
    with pytest.raises(ConfigError, match="does not accept threads"):
        GlinerOnnxRouter(export, threads=2)
    GlinerOnnxRouter(export)  # without threads: accepted


@pytest.mark.parametrize("threads", [0, -1, True, "2", 1.5])
def test_onnx_threads_must_be_a_positive_integer(tmp_path, threads):
    with pytest.raises(ConfigError, match="threads"):
        GlinerOnnxRouter(_export(tmp_path / "e"), threads=threads)


# -- YAML (build_router) ---------------------------------------------------------------


def _point(router, instruction=""):
    return DecisionPoint(
        name="p", source="s", labels=LABELS, fallback="t2", router=router, instruction=instruction
    )


def test_yaml_keys(tmp_path, monkeypatch):
    export = _export(tmp_path / "e")
    router = build_router(
        _point(
            {
                "type": "gliner-onnx",
                "export_dir": str(export),
                "threads": 2,
                "task": "intent",
                "default_instruction": "",
            }
        ),
        tmp_path,
    )
    assert isinstance(router, GlinerOnnxRouter)
    assert (router.threads, router.task, router.default_instruction) == (2, "intent", "")
    seen: dict = {}
    _fake_gliner(monkeypatch, seen)
    torch_router = build_router(
        _point({"type": "gliner", "task": "intent", "default_instruction": "Q?"}), tmp_path
    )
    assert isinstance(torch_router, GlinerRouter)
    assert (torch_router.task, torch_router.default_instruction) == ("intent", "Q?")


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"threads": 0}, "threads: positive integer"),
        ({"threads": "4"}, "threads: positive integer"),
        ({"task": 3}, "task name"),
        ({"default_instruction": 3}, "default_instruction: text expected"),
        ({"default_instruction": "a (b)"}, "reserved"),
    ],
)
def test_yaml_errors(tmp_path, extra, message):
    export = _export(tmp_path / "e")
    with pytest.raises(ConfigError, match=message):
        build_router(_point({"type": "gliner-onnx", "export_dir": str(export), **extra}), tmp_path)


# -- doctor ----------------------------------------------------------------------------


def _workflow(tmp_path, router, instruction=None):
    cfg = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
    cfg["routing"]["router"] = router
    if instruction is not None:
        cfg["routing"]["instruction"] = instruction
    else:
        cfg["routing"].pop("instruction", None)
    path = tmp_path / "w.yaml"
    path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    return path


def _notes(report):
    return [c.message for c in report.checks if "empty instruction" in c.message]


def test_doctor_points_out_the_legacy_onnx_instruction(tmp_path):
    pytest.importorskip("onnxruntime")
    pytest.importorskip("tokenizers")
    export = _export(tmp_path / "e")
    legacy = _workflow(tmp_path, {"type": "gliner-onnx", "export_dir": str(export)})
    assert len(_notes(diagnose(legacy))) == 1
    explicit = _workflow(
        tmp_path, {"type": "gliner-onnx", "export_dir": str(export), "default_instruction": ""}
    )
    assert _notes(diagnose(explicit)) == []
    with_instruction = _workflow(
        tmp_path, {"type": "gliner-onnx", "export_dir": str(export)}, instruction="Which?"
    )
    assert _notes(diagnose(with_instruction)) == []
