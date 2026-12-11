"""0.8.0.dev0 review RC-01 (RevueCode; also R8-4, S8-10): one contract for ``approve_all``.

The runtime warning, the ``AutoApprovalWarning`` docstring, the starter template and
``docs/configuration.md`` still promised "0.8.0 will refuse it" (without ``trial_only``),
while 0.8.0 refuses on the command line *even with* ``trial_only`` and the Python API
never refuses. The contract, now stated the same way everywhere:

- command line (``run``/``resume``): every automatic approval (reviewer missing from
  ``humans``, ``type: approve_all``, ``trial_only`` or not) is refused (exit code 2)
  without ``--allow-approve-all``;
- Python API: never refused; ``AutoApprovalWarning`` unless ``trial_only: true``, whose
  only effect is to silence that warning.
"""

from __future__ import annotations

import re
import warnings
from pathlib import Path

import pytest
import yaml

from helpers import base_config
from petri_decide import AutoApprovalWarning, Orchestrator
from test_cli import call

ROOT = Path(__file__).resolve().parents[1]
TEXT = "plainte du client"  # routed to human review
FUTURE_PROMISE = re.compile(r"will refuse|refusal from 0\.8|0\.8\.0 will", re.IGNORECASE)


def _write(tmp_path: Path, humans: dict | None) -> Path:
    cfg = base_config()
    if humans is not None:
        cfg["humans"] = humans
    path = tmp_path / "w.yaml"
    path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    return path


def test_runtime_warning_states_the_contract_without_a_future_promise(tmp_path):
    with pytest.warns(AutoApprovalWarning) as caught:
        Orchestrator(_write(tmp_path, {"default": {"type": "approve_all"}}))
    message = str(caught[0].message)
    assert not FUTURE_PROMISE.search(message), message
    assert "--allow-approve-all" in message and "Python API" in message


def test_trial_only_silences_the_python_warning_only(tmp_path):
    config = _write(tmp_path, {"default": {"type": "approve_all", "trial_only": True}})
    with warnings.catch_warnings():
        warnings.simplefilter("error", AutoApprovalWarning)
        assert Orchestrator(config).run(TEXT).final_state == "done"
    code, out, err = call("run", config, TEXT)
    assert code == 2 and out == ""
    assert "trial_only" in err and "--allow-approve-all" in err


@pytest.mark.parametrize(
    "path",
    [
        "src/petri_decide/_run/assembly.py",
        "src/petri_decide/errors.py",
        "src/petri_decide/cli.py",
        "src/petri_decide/templates/workflow.yaml",
        "examples/workflow.yaml",
        "examples/llm/workflow.yaml",
        "docs/configuration.md",
        "docs/api.md",
        "docs/migration-0.7.0.md",
    ],
)
def test_no_future_version_promise_about_approve_all(path: str):
    text = (ROOT / path).read_text(encoding="utf-8")
    assert not FUTURE_PROMISE.search(text), FUTURE_PROMISE.search(text)


def test_configuration_md_states_both_sides_of_the_contract():
    text = (ROOT / "docs" / "configuration.md").read_text(encoding="utf-8")
    section = text.split("## `humans`", 1)[1].split("\n## ", 1)[0]
    assert "--allow-approve-all" in section
    assert "even `trial_only`" in section
    assert "The Python API never refuses" in section
    assert "only silences the `AutoApprovalWarning`" in section
