"""Phase 4 (F): the CI covers what is announced (quality, matrix, package)."""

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
    commands = _commands(_jobs()["quality"])
    for expected in ("ruff check", "ruff format --check", "mypy"):
        assert expected in commands


def test_matrix_covers_three_systems_and_three_pythons():
    matrix = _jobs()["tests"]["strategy"]["matrix"]
    assert set(matrix["os"]) == {"ubuntu-latest", "windows-latest", "macos-latest"}
    assert matrix["python"] == ["3.11", "3.12", "3.13"]
    assert "pytest" in _commands(_jobs()["tests"])


def test_package_job_builds_checks_and_installs_the_wheel():
    commands = _commands(_jobs()["package"])
    for expected in (
        "python -m build",
        "twine check",
        "pip install dist/*.whl",
        "examples/hello.py",
        "doctor",
        "init my-project",
        "verify",
        " run ",
    ):
        assert expected in commands, expected


def test_classifiers_match_the_matrix():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    versions = {c.rsplit(" ", 1)[-1] for c in project["classifiers"] if "Python :: 3." in c}
    assert versions == {"3.11", "3.12", "3.13"}
    assert project["requires-python"] == ">=3.11"


PUBLISH = ROOT / ".github" / "workflows" / "publish.yml"


def _publish():
    # PyYAML reads the bare key ``on`` as True.
    return yaml.safe_load(PUBLISH.read_text(encoding="utf-8"))


def test_publish_is_triggered_by_a_version_tag_only():
    triggers = _publish()[True]
    assert set(triggers) == {"push"}
    assert triggers["push"] == {"tags": ["v*"]}


def test_publish_uses_trusted_publishing_without_a_token():
    workflow = _publish()
    assert workflow["permissions"] == {"contents": "read"}
    publish = workflow["jobs"]["publish"]
    assert publish["permissions"] == {"id-token": "write"}
    assert publish["environment"]["name"] == "pypi"
    # 0.6.0: also after the provenance attestation (exact list: Tests T2-6).
    assert publish["needs"] == ["build", "attest"]
    assert workflow["jobs"]["attest"]["needs"] == "build"
    steps = publish["steps"]
    assert any(s.get("uses", "").startswith("pypa/gh-action-pypi-publish@") for s in steps)
    assert not any("with" in s and "password" in s["with"] for s in steps)
    assert "secrets." not in PUBLISH.read_text(encoding="utf-8")


def test_publish_checks_the_tag_and_the_distributions_first():
    commands = _commands(_publish()["jobs"]["build"])
    for expected in (
        '"v$VERSION" != "$GITHUB_REF_NAME"',
        "python -m build",
        "twine check --strict",
    ):
        assert expected in commands, expected
