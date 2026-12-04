"""0.6.0, round 3b (Tests R3-4 / SecOps R3-A): a strict supply-chain mode that works installed.

Pinning stays a warning by default: refusing an unpinned model or an export without
``sha256:`` would break every existing configuration, and petri-decide cannot know the
right commit or digest for the user.

The third round documented Python's filter ``-W error::petri_decide.SupplyChainWarning``
as the strict mode. Python processes ``-W`` and ``PYTHONWARNINGS`` before ``site-packages``
is on ``sys.path``, so for an installed package it prints "invalid module name" and ignores
the filter: it only worked with ``PYTHONPATH=src``. The strict mode is now internal: the
environment variable ``PETRI_DECIDE_STRICT_SUPPLY_CHAIN=1`` turns the warning into a
``ConfigError``, and ``warnings.simplefilter("error", SupplyChainWarning)`` in the
application stays the in-process alternative. Every subprocess here runs the installed
package, without ``PYTHONPATH``.
"""

import os
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

from petri_decide import ConfigError, SupplyChainWarning
from petri_decide.routing import gliner

ROOT = Path(__file__).resolve().parents[1]
STRICT = "PETRI_DECIDE_STRICT_SUPPLY_CHAIN"
# The supply-chain check comes before the optional gliner2 import: without the extra,
# the constructor then raises a ConfigError about the missing extra, printed as "extra".
UNPINNED = (
    "import sys\n"
    "from petri_decide import ConfigError\n"
    "from petri_decide.routing.gliner import GlinerRouter\n"
    "try:\n"
    "    GlinerRouter('org/model')\n"
    "except ConfigError as exc:\n"
    "    if 'revision' in str(exc):\n"
    "        print('REFUSED', exc)\n"
    "        sys.exit(3)\n"
    "    print('extra')\n"
)


def _python(*args, env=None):
    clean = {k: v for k, v in os.environ.items() if k not in (STRICT, "PYTHONPATH")}
    return subprocess.run(
        [sys.executable, *args, "-c", UNPINNED],
        capture_output=True,
        text=True,
        env={**clean, **(env or {})},
        check=False,
    )


def test_the_subprocess_runs_the_installed_package_not_the_source_tree():
    done = subprocess.run(
        [sys.executable, "-c", "import petri_decide; print(petri_decide.__file__)"],
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
        check=True,
    )
    import petri_decide

    assert done.stdout.strip() == petri_decide.__file__


def test_unpinned_model_only_warns_by_default():
    done = _python()
    assert done.returncode == 0, done.stdout + done.stderr
    assert "SupplyChainWarning" in done.stderr


@pytest.mark.parametrize("value", ["1", "true", "YES", "on"])
def test_the_environment_variable_refuses_an_unpinned_model(value):
    done = _python(env={STRICT: value})
    assert done.returncode == 3, done.stdout + done.stderr
    assert STRICT in done.stdout


@pytest.mark.parametrize("value", ["", "0", "false", "No", "off"])
def test_the_environment_variable_can_be_off(value):
    assert _python(env={STRICT: value}).returncode == 0


def test_an_unknown_value_is_refused_rather_than_ignored(monkeypatch):
    monkeypatch.setenv(STRICT, "strict")
    with pytest.raises(ConfigError, match=STRICT):
        gliner.warn_supply_chain("model org/model without revision")


def test_strict_mode_in_process(monkeypatch):
    monkeypatch.setenv(STRICT, "1")
    with pytest.raises(ConfigError, match="without revision.*" + STRICT):
        gliner.warn_supply_chain("model org/model without revision")
    assert gliner.warn_supply_chain(None) is None


def test_the_in_process_warning_filter_also_refuses(monkeypatch):
    monkeypatch.delenv(STRICT, raising=False)
    with warnings.catch_warnings():
        warnings.simplefilter("error", SupplyChainWarning)
        with pytest.raises(SupplyChainWarning, match="without revision"):
            gliner.warn_supply_chain("model org/model without revision")


def test_the_python_w_filter_is_no_longer_documented():
    """It is silently ignored for an installed package ("invalid module name")."""
    for name in ("SECURITY.md", "docs/production.md", "docs/migration-0.6.0.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "error::petri_decide" not in text, name


def test_security_and_production_state_the_risk_and_the_strict_mode():
    for name in ("SECURITY.md", "docs/production.md", "docs/migration-0.6.0.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert f"{STRICT}=1" in text, name
        assert 'simplefilter("error", SupplyChainWarning)' in text, name
    security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "Risk level" in security


def test_cli_doc_says_doctor_reports_rather_than_refuses():
    """Round 3c (SecOps R3-A info): ``doctor`` loads no model and keeps warning."""
    text = " ".join((ROOT / "docs" / "cli.md").read_text(encoding="utf-8").split())
    assert "every command refuses" not in text
    assert "`doctor` does not refuse" in text
