"""0.6.0: CI/CD supply chain and coverage (SecOps M6, F6; RevueCode m7, m8, S5; tests T-CI).

Red on 0.5.0: actions referenced by mutable tags (including the publishing action, in the
job that holds the OIDC token), checkout keeping the token, unpinned build tools, CI not
triggered by a push on ``master``, no coverage gate, ruff/mypy only on 3.12, no
dependency audit, version written in two places, mypy failing without the ``[onnx]``
extra (``huggingface_hub``).
"""

from __future__ import annotations

import re
import tomllib

import pytest
import yaml

from helpers import ROOT

WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
CI = ROOT / ".github" / "workflows" / "ci.yml"
PUBLISH = ROOT / ".github" / "workflows" / "publish.yml"
SHA_REF = re.compile(r"^[\w.-]+/[\w.-]+(/[\w./-]+)?@[0-9a-f]{40}$")


def _load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _steps(path):
    for name, job in _load(path)["jobs"].items():
        for step in job.get("steps", []):
            yield name, step


def _commands(job):
    return "\n".join(step.get("run", "") for step in job["steps"])


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_action_is_pinned_by_commit(path):
    unpinned = [
        f"{job}: {step['uses']}"
        for job, step in _steps(path)
        if "uses" in step and not SHA_REF.match(step["uses"])
    ]
    assert unpinned == []
    # The tag stays readable next to the SHA (``# v4.4.0``), for Dependabot and humans.
    for line in path.read_text(encoding="utf-8").splitlines():
        if "uses:" in line:
            assert re.search(r"@[0-9a-f]{40}\s+#\s*v\d", line), line


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_checkout_does_not_keep_the_token(path):
    for job, step in _steps(path):
        if step.get("uses", "").startswith("actions/checkout@"):
            assert step.get("with", {}).get("persist-credentials") is False, job


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_build_tools_are_installed_with_hashes(path):
    for job, step in _steps(path):
        command = step.get("run", "")
        if re.search(r"pip install[^\n]*\b(build|twine|pip-audit)\b", command):
            assert "--require-hashes" in command, f"{job}: {command}"


def test_requirement_files_are_fully_hashed():
    for name in ("requirements-build.txt", "requirements-audit.txt"):
        text = (ROOT / ".github" / name).read_text(encoding="utf-8")
        pins = [line for line in text.splitlines() if re.match(r"^[A-Za-z0-9_.-]+==", line)]
        assert pins, name
        assert text.count("--hash=sha256:") >= len(pins), name


def test_ci_runs_on_main_and_master():
    triggers = _load(CI)[True]  # PyYAML reads the bare key ``on`` as True
    assert set(triggers["push"]["branches"]) >= {"main", "master"}
    assert "pull_request" in triggers


def test_ci_enforces_coverage_with_onnx():
    tests = _load(CI)["jobs"]["tests"]
    commands = _commands(tests)
    assert "--cov=petri_decide" in commands and "--cov-fail-under=97" in commands
    assert ".[dev,onnx]" in commands


def test_ci_enforces_coverage_without_onnx_too():
    """Tests T2-5: the code paths of a base install are covered too (95 %, measured 97.3 % on 3.13)."""
    job = _load(CI)["jobs"]["tests-base"]
    commands = _commands(job)
    assert '".[dev]"' in commands and "onnx" not in commands
    assert "--cov=petri_decide" in commands and "--cov-fail-under=95" in commands
    assert job["strategy"]["matrix"]["python"] == ["3.11", "3.13"]
    assert job["runs-on"] == "ubuntu-latest"


def test_quality_runs_on_the_minimum_python():
    quality = _load(CI)["jobs"]["quality"]
    assert "3.11" in quality["strategy"]["matrix"]["python"]


def test_ci_audits_the_dependencies():
    audit = _load(CI)["jobs"]["audit"]
    commands = _commands(audit)
    assert "pip-audit" in commands
    assert "[all,onnx]" in commands and "[gliner]" in commands


def test_dependabot_watches_actions_and_pip():
    config = _load(ROOT / ".github" / "dependabot.yml")
    ecosystems = {update["package-ecosystem"] for update in config["updates"]}
    assert {"github-actions", "pip"} <= ecosystems


def test_publish_attests_the_distributions():
    jobs = _load(PUBLISH)["jobs"]
    attest = [j for j in jobs.values() if any("attest" in s.get("uses", "") for s in j["steps"])]
    assert attest and attest[0]["permissions"].get("attestations") == "write"
    assert "id-token" not in jobs["build"].get("permissions", {})


def test_version_has_a_single_source():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "version" not in project["project"]
    assert "version" in project["project"]["dynamic"]
    dynamic = project["tool"]["setuptools"]["dynamic"]["version"]
    assert dynamic == {"attr": "petri_decide._version.__version__"}
    assert "_version.py" in PUBLISH.read_text(encoding="utf-8")


def test_mypy_does_not_need_the_onnx_extra():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    ignored = {
        module
        for override in project["tool"]["mypy"]["overrides"]
        if override.get("ignore_missing_imports")
        for module in override["module"]
    }
    assert {"huggingface_hub", "huggingface_hub.*"} & ignored
