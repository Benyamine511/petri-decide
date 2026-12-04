"""Third round of 0.6.0 (SecOps E3): the strict supply-chain mode is real and documented.

Pinning stays a warning by default: refusing an unpinned model or an export without
``sha256:`` would break every existing configuration, and petri-decide cannot know the
right commit or digest for the user. The opt-in strict mode is Python's own warning
filter, ``-W error::petri_decide.SupplyChainWarning`` (or ``PYTHONWARNINGS``): this
checks that it really refuses an unpinned model, and that SECURITY.md and
docs/production.md state the risk level and the mechanism.
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLAG = "error::petri_decide.SupplyChainWarning"
# The warning comes before the optional gliner2 import: without the extra, the
# constructor then raises ConfigError, which the snippet ignores.
UNPINNED = (
    "from petri_decide import ConfigError\n"
    "from petri_decide.routing.gliner import GlinerRouter\n"
    "try:\n"
    "    GlinerRouter('org/model')\n"
    "except ConfigError:\n"
    "    pass\n"
)


def _python(*args, env=None):
    return subprocess.run(
        [sys.executable, *args, "-c", UNPINNED],
        capture_output=True,
        text=True,
        env={**os.environ, **(env or {})},
        check=False,
    )


def test_unpinned_model_only_warns_by_default():
    assert _python().returncode == 0


def test_w_error_refuses_an_unpinned_model():
    done = _python("-W", FLAG)
    assert done.returncode != 0
    assert "SupplyChainWarning" in done.stderr


def test_pythonwarnings_refuses_an_unpinned_model():
    done = _python(env={"PYTHONWARNINGS": FLAG})
    assert done.returncode != 0
    assert "SupplyChainWarning" in done.stderr


def test_security_and_production_state_the_risk_and_the_strict_mode():
    for name in ("SECURITY.md", "docs/production.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "-W error::petri_decide.SupplyChainWarning" in text, name
        assert "PYTHONWARNINGS" in text, name
    security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "Risk level" in security
