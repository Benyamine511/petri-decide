"""Phase 3, item 4: the code of a configuration or an export does not pollute ``sys.path``.

In 0.3.0, the folder of the configuration (``callable``, ``output_model``, hooks) and the
one of a GLiNER ONNX export stayed at the head of ``sys.path``: any module of the same
name placed next to them then shadowed the original for the rest of the process (r11).
"""

from __future__ import annotations

import importlib.util
import sys

import pytest
import yaml

from helpers import TEMPLATE, load_yaml
from petri_decide import ConfigError, GlinerOnnxRouter, LabelSpec, Orchestrator
from petri_decide.execution.builtin import import_callable

FAKE_RUNTIME = (
    "VALEUR = {value!r}\n"
    "class Task:\n"
    "    def __init__(self, name, labels, instruction):\n"
    "        self.name, self.labels = name, labels\n"
    "class GlinerOnnx:\n"
    "    def __init__(self, model, tokenizer):\n"
    "        pass\n"
    "    def probabilities(self, text, tasks):\n"
    "        t = tasks[0]\n"
    "        return {{t.name: {{n: VALEUR for n in t.labels}}}}\n"
)
LABELS = [LabelSpec("a", "ta"), LabelSpec("b", "tb")]


@pytest.fixture
def clean_modules():
    before = set(sys.modules)
    yield
    for name in set(sys.modules) - before:
        if name.startswith(("p3_", "gliner_onnx", "petri_decide_gliner_onnx")):
            del sys.modules[name]


def test_import_callable_restores_sys_path(tmp_path, clean_modules):
    (tmp_path / "p3_voisin.py").write_text("X = 1\n")
    (tmp_path / "p3_outils.py").write_text("import p3_voisin\ndef f(t):\n    return p3_voisin.X\n")
    path_before = list(sys.path)
    f = import_callable("p3_outils:f", tmp_path)
    assert f(None) == 1  # the neighbor import at load time works
    assert sys.path == path_before
    assert importlib.util.find_spec("p3_autre_module") is None
    (tmp_path / "p3_autre_module.py").write_text("")
    assert importlib.util.find_spec("p3_autre_module") is None  # non-shadowing folder


def test_config_loading_leaves_sys_path_untouched(tmp_path, clean_modules):
    (tmp_path / "p3_exec.py").write_text("def run(t):\n    t.charge(1)\n    return 'ok'\n")
    config = load_yaml(TEMPLATE)
    config["executors"]["llm"] = {"type": "python", "callable": "p3_exec:run"}
    (tmp_path / "wf.yaml").write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    path_before = list(sys.path)
    result = Orchestrator(tmp_path / "wf.yaml").run("Compare A et B et recommande la meilleure.")
    assert result.output == "ok"
    assert sys.path == path_before


def test_same_module_name_in_two_folders_is_reported(tmp_path, clean_modules):
    for name, value in (("un", 1), ("deux", 2)):
        (tmp_path / name).mkdir()
        (tmp_path / name / "p3_tools.py").write_text(f"def f(t):\n    return {value}\n")
    assert import_callable("p3_tools:f", tmp_path / "un")(None) == 1
    with pytest.raises(ConfigError, match="name conflict"):
        import_callable("p3_tools:f", tmp_path / "deux")


def test_gliner_onnx_runtime_is_loaded_from_its_own_file(tmp_path, clean_modules):
    exports = []
    for name, value in (("export_a", 0.25), ("export_b", 0.75)):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "gliner_onnx.py").write_text(FAKE_RUNTIME.format(value=value))
        (directory / "model.onnx").write_bytes(b"")  # 0.4: files checked
        (directory / "tokenizer.json").write_text("{}")
        exports.append(directory)
    path_before = list(sys.path)
    router_a = GlinerOnnxRouter(exports[0])
    router_b = GlinerOnnxRouter(exports[1])
    assert sys.path == path_before
    assert "gliner_onnx" not in sys.modules
    assert router_a.probabilities("x", LABELS, "") == {"a": 0.25, "b": 0.25}
    assert router_b.probabilities("x", LABELS, "") == {"a": 0.75, "b": 0.75}


def test_gliner_onnx_missing_runtime_is_a_clear_error(tmp_path):
    with pytest.raises(ConfigError, match=r"gliner_onnx\.py not found"):
        GlinerOnnxRouter(tmp_path)
