"""Phase 3, item 18: complete installation extras and clear errors.

In 0.3.0, the ``[gliner]`` extra installed ``gliner2`` without its ``local`` extra (neither
``transformers`` nor ``peft``): ``GlinerRouter`` failed with a raw
``ModuleNotFoundError``. A missing dependency now gives a ``ConfigError`` that says what
to install, for ``gliner`` as for ``gliner-onnx``.
"""

from __future__ import annotations

import ast
import tomllib
from pathlib import Path

import pytest

from petri_decide import ConfigError
from petri_decide.routing import gliner

ROOT = Path(__file__).resolve().parents[1]
EXTRAS = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
    "optional-dependencies"
]


def test_gliner_extra_installs_local_inference():
    assert any(dep.startswith("gliner2[local]") for dep in EXTRAS["gliner"])
    transformers = [d for d in EXTRAS["gliner"] if d.startswith("transformers")]
    # 0.6.0: transformers 4.x is vulnerable; gliner2 >= 2.2 accepts transformers 5.
    assert transformers and ">=5.10" in transformers[0]


def _imported_top_modules(folder: Path) -> set[str]:
    names: set[str] = set()
    for file in folder.rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names.update(alias.name.partition(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names.add(node.module.partition(".")[0])
    return names


def test_dev_extra_matches_what_the_tests_use():
    dev = " ".join(EXTRAS["dev"])
    used = _imported_top_modules(ROOT / "tests")
    # hypothesis is only added to the dev dependencies if a test uses it.
    assert ("hypothesis" in used) == ("hypothesis" in dev)


def test_missing_gliner_dependency_says_what_to_install(monkeypatch):
    def missing(name):
        raise ModuleNotFoundError(f"No module named {'transformers'!r}", name="transformers")

    monkeypatch.setattr(gliner.importlib, "import_module", missing)
    with pytest.raises(ConfigError, match="module 'transformers' not found") as info:
        gliner.GlinerRouter()
    message = str(info.value)
    assert "'transformers' not found" in message
    assert 'pip install "petri-decide[gliner]"' in message


def test_missing_onnx_dependency_says_what_to_install(tmp_path):
    (tmp_path / "gliner_onnx.py").write_text(
        "import petri_module_absent_pour_le_test\n", encoding="utf-8"
    )
    # 0.6.0: the export's files are checked before its code runs.
    (tmp_path / "model.onnx").write_bytes(b"")
    (tmp_path / "tokenizer.json").write_text("{}", encoding="utf-8")
    with pytest.raises(
        ConfigError, match="module 'petri_module_absent_pour_le_test' not found"
    ) as info:
        gliner.GlinerOnnxRouter(tmp_path)
    message = str(info.value)
    assert "gliner-onnx" in message and "petri_module_absent_pour_le_test" in message
    assert 'pip install "petri-decide[onnx]"' in message
