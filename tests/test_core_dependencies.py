"""Phase 4: PyYAML becomes a core dependency.

Before 0.4: ``pip install petri-decide`` then ``petri-decide init`` / ``verify`` failed on
the generated YAML workflow as long as the ``[yaml]`` extra was not installed.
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
    assert project["optional-dependencies"]["yaml"] == ["pyyaml>=6"]  # 0.3 compatibility


def test_missing_pyyaml_gives_a_clear_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "yaml", None)
    with pytest.raises(ConfigError, match="PyYAML"):
        load_config(TEMPLATE)


def test_doctor_checks_pyyaml():
    assert [c.status for c in diagnose().checks if c.name == "pyyaml"] == ["ok"]
