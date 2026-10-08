"""Phase 4 : ``run``/``resume`` en CLI refusent l'approbation automatique *implicite*.

Avant 0.4 : un relecteur sans politique dans ``humans`` approuvait toutes les revues en
silence lors d'un ``petri-decide run`` (seul ``verify`` le signalait). Désormais : erreur
(code 2) sauf ``--allow-approve-all`` ; un ``type: approve_all`` écrit dans la
configuration reste accepté (choix explicite) avec un avertissement sur stderr.
"""

from __future__ import annotations

import yaml

from helpers import TEMPLATE, base_config
from petri_decide import FileCheckpointStore, Orchestrator
from test_cli import call

TEXT = "plainte du client"  # routé vers la revue humaine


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
    assert "relecteur(s) default sans politique dans humans" in err
    assert "--allow-approve-all" in err and "humans.default: {type: approve_all}" in err


def test_run_accepts_implicit_approve_all_with_flag(tmp_path):
    code, out, err = call("run", _write(tmp_path), TEXT, "--allow-approve-all")
    assert code == 0 and '"final_state": "done"' in out
    assert "avertissement : relecteur 'default'" in err and "faute de configuration" in err


def test_explicit_approve_all_in_config_runs_with_a_warning(tmp_path):
    code, out, err = call("run", _write(tmp_path, {"default": {"type": "approve_all"}}), TEXT)
    assert code == 0 and '"final_state": "done"' in out
    assert "avertissement : relecteur 'default' : approuve automatiquement" in err


def test_template_still_runs_without_flag():
    code, _, err = call("run", TEMPLATE, "Résume ce texte.")
    assert code == 0 and "avertissement : relecteur 'default'" in err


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
    """L'API Python ne change pas : seul verify() avertit, comme en 0.3."""
    result = Orchestrator(_write(tmp_path)).run(TEXT)
    assert result.final_state == "done"
