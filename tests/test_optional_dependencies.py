"""Phase 3, point 18 : extras d'installation complets et erreurs claires.

Avant 0.3.1, l'extra ``[gliner]`` installait ``gliner2`` sans son extra ``local`` (ni
``transformers`` ni ``peft``) : ``GlinerRouter`` échouait sur un ``ModuleNotFoundError``
brut. Une dépendance absente donne maintenant une ``ConfigError`` qui dit quoi
installer, pour ``gliner`` comme pour ``gliner-onnx``.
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
    assert transformers and "<5" in transformers[0]  # bornes de gliner2[local]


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
    # hypothesis n'est ajouté aux dépendances de dev que si un test l'utilise.
    assert ("hypothesis" in used) == ("hypothesis" in dev)


def test_missing_gliner_dependency_says_what_to_install(monkeypatch):
    def missing(name):
        raise ModuleNotFoundError(f"No module named {'transformers'!r}", name="transformers")

    monkeypatch.setattr(gliner.importlib, "import_module", missing)
    with pytest.raises(ConfigError) as info:
        gliner.GlinerRouter()
    message = str(info.value)
    assert "'transformers' introuvable" in message
    assert 'pip install "petri-decide[gliner]"' in message


def test_missing_onnx_dependency_says_what_to_install(tmp_path):
    (tmp_path / "gliner_onnx.py").write_text(
        "import petri_module_absent_pour_le_test\n", encoding="utf-8"
    )
    with pytest.raises(ConfigError) as info:
        gliner.GlinerOnnxRouter(tmp_path)
    message = str(info.value)
    assert "gliner-onnx" in message and "petri_module_absent_pour_le_test" in message
    assert 'pip install "petri-decide[onnx]"' in message
