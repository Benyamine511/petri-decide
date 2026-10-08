"""Phase 4 : PyYAML devient une dépendance du cœur.

Avant 0.4 : ``pip install petri-decide`` puis ``petri-decide init`` / ``verify`` échouait
sur le workflow YAML généré tant que l'extra ``[yaml]`` n'était pas installé.
"""

from __future__ import annotations

import sys
import tomllib

import pytest

from helpers import ROOT, TEMPLATE
from petri_decide import ConfigError, load_config
from petri_decide.doctor import diagnose


def _project():
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]


def test_pyyaml_is_a_core_dependency_and_the_extra_still_exists():
    project = _project()
    assert any(dep.startswith("pyyaml") for dep in project["dependencies"])
    assert project["optional-dependencies"]["yaml"] == ["pyyaml>=6"]  # compatibilité 0.3


def test_missing_pyyaml_gives_a_clear_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "yaml", None)
    with pytest.raises(ConfigError, match="PyYAML"):
        load_config(TEMPLATE)


def test_doctor_checks_pyyaml():
    assert [c.status for c in diagnose().checks if c.name == "pyyaml"] == ["ok"]
