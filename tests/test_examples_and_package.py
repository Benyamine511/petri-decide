"""Runnable examples, public API and package metadata."""

import importlib.metadata
import subprocess
import sys
import tomllib
from importlib import resources

import petri_decide
from helpers import CLAIMS_DIR, EXAMPLES, ROOT, TEMPLATE


def test_example_workflow_is_the_template():
    assert (EXAMPLES / "workflow.yaml").read_text() == TEMPLATE.read_text()


def test_quickstart_runs():
    done = subprocess.run(
        [sys.executable, str(EXAMPLES / "quickstart.py")],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "deployed via route_llm > llm_failed > relaunch > run_llm > approve" in done.stdout


def test_claims_example_runs():
    done = subprocess.run(
        [sys.executable, "run_claims.py"],
        cwd=CLAIMS_DIR,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "closed via" in done.stdout and "over_limit > manager_ok" in done.stdout


def test_version_matches_pyproject():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    dynamic = pyproject["tool"]["setuptools"]["dynamic"]["version"]  # 0.6.0: single source
    assert dynamic == {"attr": "petri_decide._version.__version__"}
    assert importlib.metadata.version("petri-decide") == petri_decide.__version__


def test_public_api_and_package_data():
    for name in petri_decide.__all__:
        assert hasattr(petri_decide, name), name
    files = resources.files("petri_decide")
    assert files.joinpath("py.typed").is_file()
    assert files.joinpath("templates/workflow.yaml").is_file()
