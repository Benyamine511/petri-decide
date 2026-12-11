"""Phase 4: ``run``/``resume`` on the CLI refuse automatic approval without the flag.

Before 0.4: a reviewer without a policy in ``humans`` silently approved every review
during a ``petri-decide run`` (only ``verify`` reported it). Now: error (exit code 2)
unless ``--allow-approve-all``. 0.8.0 (audit B6): the same rule for a ``type:
approve_all`` written in the configuration (0.7.1 accepted it with a warning, so the flag
had no effect on the reference workflow).
"""

from __future__ import annotations

import yaml

from helpers import TEMPLATE, base_config
from petri_decide import FileCheckpointStore, Orchestrator
from test_cli import call

TEXT = "plainte du client"  # routed to human review


def _write(tmp_path, humans=None):
    cfg = base_config()
    if humans is not None:
        cfg["humans"] = humans
    path = tmp_path / "w.yaml"
    path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    return path


def test_run_refuses_implicit_approve_all(tmp_path):
    code, out, err = call("run", _write(tmp_path), TEXT)
    assert code == 2 and out == ""
    assert "reviewer(s) default without a policy in humans" in err
    assert "--allow-approve-all" in err
    # 0.8.0: declaring approve_all in the configuration no longer avoids the flag.
    assert "humans.default: {type: approve_all}" not in err


def test_run_accepts_implicit_approve_all_with_flag(tmp_path):
    code, out, err = call("run", _write(tmp_path), TEXT, "--allow-approve-all")
    assert code == 0 and '"final_state": "done"' in out
    assert "warning: reviewer 'default'" in err and "for lack of configuration" in err


def test_explicit_approve_all_in_config_needs_the_flag(tmp_path):
    config = _write(tmp_path, {"default": {"type": "approve_all"}})
    code, out, err = call("run", config, TEXT)
    assert code == 2 and out == "" and "configured as approve_all" in err
    code, out, err = call("run", config, TEXT, "--allow-approve-all")
    assert code == 0 and '"final_state": "done"' in out
    assert "warning: reviewer 'default': automatically approves" in err


def test_template_runs_with_the_flag_and_a_warning():
    code, _, err = call("run", TEMPLATE, "Résume ce texte.")
    assert code == 2 and "configured as approve_all" in err
    code, _, err = call("run", TEMPLATE, "Résume ce texte.", "--allow-approve-all")
    assert code == 0 and "warning: reviewer 'default'" in err


def test_real_reviewer_policy_gives_no_warning(tmp_path):
    code, out, err = call("run", _write(tmp_path, {"default": {"type": "reject_all"}}), TEXT)
    assert code == 0 and '"final_state": "rejected"' in out and err == ""


def test_resume_applies_the_same_rule(tmp_path):
    config = _write(tmp_path)
    store = FileCheckpointStore(tmp_path / "ckpt")
    Orchestrator(config, checkpoints=store).run(TEXT, run_id="r1")
    code, _, err = call("resume", config, "r1", "--checkpoints", tmp_path / "ckpt")
    assert code == 2 and "--allow-approve-all" in err
    code, out, _ = call(
        "resume", config, "r1", "--checkpoints", tmp_path / "ckpt", "--allow-approve-all"
    )
    assert code == 0 and '"final_state": "done"' in out


def test_python_api_is_unchanged(tmp_path):
    """The Python API does not change: only verify() warns, as in 0.3."""
    result = Orchestrator(_write(tmp_path)).run(TEXT)
    assert result.final_state == "done"
