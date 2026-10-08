"""Phase 4 (F) : la CI couvre ce qui est annoncé (qualité, matrice, paquet)."""

from __future__ import annotations

import tomllib

import yaml

from helpers import ROOT

CI = ROOT / ".github" / "workflows" / "ci.yml"


def _jobs():
    return yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]


def _commands(job):
    return "\n".join(step.get("run", "") for step in job["steps"])


def test_quality_job_runs_ruff_format_and_mypy():
    commands = _commands(_jobs()["qualite"])
    for expected in ("ruff check", "ruff format --check", "mypy"):
        assert expected in commands


def test_matrix_covers_three_systems_and_three_pythons():
    matrix = _jobs()["tests"]["strategy"]["matrix"]
    assert set(matrix["os"]) == {"ubuntu-latest", "windows-latest", "macos-latest"}
    assert matrix["python"] == ["3.11", "3.12", "3.13"]
    assert "pytest" in _commands(_jobs()["tests"])


def test_package_job_builds_checks_and_installs_the_wheel():
    commands = _commands(_jobs()["paquet"])
    for expected in (
        "python -m build",
        "twine check",
        "pip install dist/*.whl",
        "examples/hello.py",
        "doctor",
        "init projet",
        "verify",
        " run ",
    ):
        assert expected in commands, expected


def test_classifiers_match_the_matrix():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    versions = {c.rsplit(" ", 1)[-1] for c in project["classifiers"] if "Python :: 3." in c}
    assert versions == {"3.11", "3.12", "3.13"}
    assert project["requires-python"] == ">=3.11"
