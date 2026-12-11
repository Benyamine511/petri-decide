"""TP-9: ``token-pii`` packaging: two optional extras, audited in CI, public names, and the
framework still imports (and validates a ``token-pii`` declaration) without them."""

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

import yaml

import petri_decide
from petri_decide import routing

ROOT = Path(__file__).resolve().parents[1]


def test_two_optional_extras():
    extras = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "optional-dependencies"
    ]
    assert extras["token-pii"] == [
        "onnxruntime>=1.17",
        "tokenizers>=0.15",
        "numpy>=1.26",
        "huggingface_hub>=0.23",
    ]
    assert extras["token-pii-torch"] == [
        "transformers>=5.10,<6",
        "torch>=2.2",
        "huggingface_hub>=0.23",
    ]
    core = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "dependencies"
    ]
    assert core == ["pyyaml>=6"]


def test_ci_audits_the_new_extras():
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    commands = "\n".join(step.get("run", "") for step in ci["jobs"]["audit"]["steps"])
    assert '"[token-pii]"' in commands and '"[token-pii-torch]"' in commands


def test_public_names():
    assert petri_decide.TokenPiiDetector is routing.TokenPiiDetector
    assert "TokenPiiDetector" in petri_decide.__all__ and "TokenPiiDetector" in routing.__all__


def test_imports_and_validates_without_the_extras(tmp_path):
    code = (
        "import sys\n"
        "for m in ('onnxruntime', 'tokenizers', 'numpy', 'torch', 'transformers', 'huggingface_hub'):\n"
        "    sys.modules[m] = None\n"
        "import petri_decide\n"
        "from petri_decide import ConfigError, load_config\n"
        "from petri_decide.routing.token_pii import TokenPiiDetector\n"
        "import helpers\n"
        "c = helpers.base_config()\n"
        "c['detectors'] = {'pii_tok': {'type': 'token-pii', 'options': {'threshold': 0.6}}}\n"
        "c['routing']['detectors'] = ['pii', 'pii_tok']\n"
        "assert load_config(c).detectors['pii_tok']['type'] == 'token-pii'\n"
        "try:\n"
        "    TokenPiiDetector()\n"
        "except ConfigError as e:\n"
        "    print(e)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT / "tests",
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert 'pip install "petri-decide[token-pii]"' in result.stdout
