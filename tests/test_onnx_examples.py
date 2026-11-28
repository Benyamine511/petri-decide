"""0.4.1, fix 4: consistent ``examples`` and few-shot between ``gliner`` and ``gliner-onnx``.

In 0.4.0, the ``gliner`` router (PyTorch) always injected the ``examples`` of the point
into the prompt (few-shot); ``gliner-onnx`` silently ignored them: same workflow, two
behaviors. The reference runtime of the ONNX export accepts ``examples`` and builds the
same prompt as gliner2 (parity measured within 2e-6). But injecting the control examples
makes the accuracy of the reference workflow drop (28/30 → 15/30, measured) and makes the
checks circular. Choice: **explicit and identical** few-shot for both routers
(``router: {..., few_shot: true}``); an ONNX runtime that cannot do it is refused at load
time instead of silently ignoring it; ``doctor`` says what is passed on.
"""

from __future__ import annotations

import sys
import types
import warnings
from pathlib import Path

import pytest
import yaml

from helpers import TEMPLATE
from petri_decide import ConfigError, GlinerOnnxRouter, GlinerRouter, LabelSpec, SupplyChainWarning
from petri_decide.doctor import diagnose
from petri_decide.routing import DecisionPoint, Example, build_router, gliner

LABELS = (LabelSpec("simple", "t1"), LabelSpec("complexe", "t2"), LabelSpec("humain", "t3"))

# Runtime modeled on gliner_onnx.py of the reference export (Task as a dataclass).
RUNTIME_WITH_EXAMPLES = """
from dataclasses import dataclass, field
SEEN = []

@dataclass
class Task:
    name: str
    labels: dict
    instruction: str | None = None
    exclusive: bool = True
    examples: list = field(default_factory=list)

class GlinerOnnx:
    def __init__(self, model, tokenizer):
        pass
    def probabilities(self, text, tasks):
        SEEN.append(tasks[0])
        return {tasks[0].name: {n: 1.0 / len(tasks[0].labels) for n in tasks[0].labels}}
"""

RUNTIME_WITHOUT_EXAMPLES = """
SEEN = []

class Task:
    def __init__(self, name, labels, instruction):
        self.name, self.labels, self.instruction = name, labels, instruction

class GlinerOnnx:
    def __init__(self, model, tokenizer):
        pass
    def probabilities(self, text, tasks):
        SEEN.append(tasks[0])
        return {tasks[0].name: {n: 1.0 / len(tasks[0].labels) for n in tasks[0].labels}}
"""

EXAMPLES = (
    Example("Traduis ce texte.", "simple"),
    Example("Compare A et B.", "complexe"),
    Example("Bonjour", "fallback"),  # not a label: never passed on
)
SENT = [("Traduis ce texte.", "simple"), ("Compare A et B.", "complexe")]


@pytest.fixture(autouse=True)
def _fresh_cache():
    gliner.clear_shared_models()
    yield
    gliner.clear_shared_models()


def make_export(path, runtime):
    path.mkdir()
    (path / "gliner_onnx.py").write_text(runtime, encoding="utf-8")
    (path / "model.onnx").write_bytes(b"")
    (path / "tokenizer.json").write_text("{}", encoding="utf-8")
    return path


def _point(router, examples=EXAMPLES):
    return DecisionPoint(
        name="p", source="s", labels=LABELS, fallback="t3", router=router, examples=examples
    )


def _seen(export):
    """Tasks received by the runtime loaded from ``export`` (private module name)."""
    runtime = str((export / "gliner_onnx.py").resolve())
    module = next(
        m
        for n, m in list(sys.modules.items())
        if n.startswith("petri_decide_gliner_onnx") and getattr(m, "__file__", None) == runtime
    )
    return module.SEEN


def _fake_torch_gliner(monkeypatch, seen):
    class Schema:
        def single(self, name, labels, **kw):
            seen["examples"] = kw.get("examples")
            return self

    class Classifier:
        @classmethod
        def from_pretrained(cls, *a, **k):
            return cls()

        def eval(self):
            return self

        def classify(self, text, schema):
            return types.SimpleNamespace(probabilities=lambda task: {"simple": 1.0})

    module = types.SimpleNamespace(Classifier=Classifier, ClassificationSchema=Schema)
    monkeypatch.setitem(sys.modules, "gliner2.classification", module)


def test_onnx_few_shot_passes_examples_to_the_runtime(tmp_path):
    export = make_export(tmp_path / "e", RUNTIME_WITH_EXAMPLES)
    spec = {"type": "gliner-onnx", "export_dir": str(export), "few_shot": True}
    router = build_router(_point(spec), tmp_path)
    router.probabilities("x", LABELS, "Quelle tâche ?")
    task = _seen(export)[-1]
    assert list(task.examples) == SENT
    assert task.instruction == "Quelle tâche ?"
    assert list(router.examples) == SENT


def test_same_default_for_both_routers_examples_are_controls_only(tmp_path, monkeypatch):
    """By default, neither gliner nor gliner-onnx injects the control examples."""
    export = make_export(tmp_path / "e", RUNTIME_WITH_EXAMPLES)
    onnx = build_router(_point({"type": "gliner-onnx", "export_dir": str(export)}), tmp_path)
    onnx.probabilities("x", LABELS, "")
    assert list(_seen(export)[-1].examples) == []
    seen: dict = {}
    _fake_torch_gliner(monkeypatch, seen)
    torch_router = build_router(_point({"type": "gliner"}), Path())
    torch_router.probabilities("x", LABELS, "")
    assert seen["examples"] == ()  # 0.4.0: both examples were injected


def test_torch_few_shot_is_explicit(monkeypatch):
    seen: dict = {}
    _fake_torch_gliner(monkeypatch, seen)
    router = build_router(_point({"type": "gliner", "few_shot": True}), Path())
    router.probabilities("x", LABELS, "")
    assert list(seen["examples"]) == SENT
    assert list(router.examples) == SENT


def test_python_api_accepts_examples(tmp_path):
    export = make_export(tmp_path / "e", RUNTIME_WITH_EXAMPLES)
    router = GlinerOnnxRouter(export, examples=[("Résume", "simple")])
    router.probabilities("x", LABELS, "")
    assert list(_seen(export)[-1].examples) == [("Résume", "simple")]


def test_runtime_without_examples_is_refused_when_few_shot_is_requested(tmp_path):
    export = make_export(tmp_path / "e", RUNTIME_WITHOUT_EXAMPLES)
    spec = {"type": "gliner-onnx", "export_dir": str(export), "few_shot": True}
    with pytest.raises(ConfigError, match=r"2 few-shot example\(s\).*does not accept examples"):
        build_router(_point(spec), tmp_path)
    with pytest.raises(ConfigError, match="does not accept examples"):
        GlinerOnnxRouter(export, examples=[("a", "simple")])


def test_runtime_without_examples_still_works_without_few_shot(tmp_path):
    """Non-regression: an old export remains usable (examples = checks only)."""
    export = make_export(tmp_path / "e", RUNTIME_WITHOUT_EXAMPLES)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        warnings.simplefilter("ignore", SupplyChainWarning)  # unpinned test export
        router = build_router(_point({"type": "gliner-onnx", "export_dir": str(export)}), tmp_path)
        assert router.probabilities("x", LABELS, "")["simple"] == pytest.approx(1 / 3)


@pytest.mark.parametrize("kind", ["gliner", "gliner-onnx"])
def test_few_shot_must_be_a_boolean(tmp_path, monkeypatch, kind):
    _fake_torch_gliner(monkeypatch, {})
    export = make_export(tmp_path / "e", RUNTIME_WITH_EXAMPLES)
    spec = {"type": kind, "few_shot": "oui"}
    if kind == "gliner-onnx":
        spec["export_dir"] = str(export)
    with pytest.raises(ConfigError, match=r"router\.few_shot: boolean expected"):
        build_router(_point(spec), tmp_path)


def _workflow(tmp_path, export, few_shot=None):
    cfg = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
    cfg["routing"]["router"] = {"type": "gliner-onnx", "export_dir": str(export)}
    if few_shot is not None:
        cfg["routing"]["router"]["few_shot"] = few_shot
    path = tmp_path / "w.yaml"
    path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("runtime", "few_shot", "status", "text"),
    [
        (RUNTIME_WITH_EXAMPLES, True, "ok", "few-shot enabled: 2 example(s) passed"),
        (RUNTIME_WITH_EXAMPLES, None, "info", "few-shot disabled: the 2 examples"),
        (RUNTIME_WITHOUT_EXAMPLES, None, "info", "few-shot disabled"),
    ],
    ids=["few-shot", "defaut", "runtime-ancien"],
)
def test_doctor_says_what_the_model_sees(tmp_path, runtime, few_shot, status, text):
    pytest.importorskip("onnxruntime")
    pytest.importorskip("tokenizers")
    report = diagnose(_workflow(tmp_path, make_export(tmp_path / "e", runtime), few_shot))
    checks = [c for c in report.checks if c.name == "router tri" and text in c.message]
    assert checks and checks[0].status == status, report.checks


def test_doctor_reports_a_refused_runtime(tmp_path):
    pytest.importorskip("onnxruntime")
    pytest.importorskip("tokenizers")
    export = make_export(tmp_path / "e", RUNTIME_WITHOUT_EXAMPLES)
    report = diagnose(_workflow(tmp_path, export, True))
    errors = [c for c in report.checks if c.status == "error"]
    assert errors and "does not accept examples" in errors[0].message and not report.ok


def test_gliner_router_exposes_examples(monkeypatch):
    _fake_torch_gliner(monkeypatch, {})
    assert GlinerRouter(examples=[("a", "simple")]).examples == (("a", "simple"),)


def test_examples_support_detection():
    class WithKwargs:
        def __init__(self, name, labels, instruction, **options):
            pass

    assert gliner._accepts_examples(WithKwargs) is True
    assert gliner._accepts_examples(dict) is False  # unreadable signature: not supported
