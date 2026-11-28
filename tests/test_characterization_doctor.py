"""Characterization tests for ``doctor._check_config``: full check list, in order.

They pin the workflow part of the diagnosis (names, statuses, messages and the extras
reported as needed) before the function is refactored.
"""

from __future__ import annotations

import pytest
import yaml

from helpers import TEMPLATE, base_config, cycle_config
from petri_decide import doctor
from petri_decide.orchestrator import Orchestrator


@pytest.fixture(autouse=True)
def _no_keys(monkeypatch):
    monkeypatch.delenv("PETRI_AUDIT_KEY", raising=False)
    monkeypatch.delenv("CHAR_KEY", raising=False)


def _run(path, load_models=False):
    report = doctor.DoctorReport()
    needed = doctor._check_config(report, path, load_models)
    return [(c.name, c.status, c.message) for c in report.checks], needed


def _write(tmp_path, cfg, name="w.yaml"):
    path = tmp_path / name
    path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    return path


def test_yaml_without_pyyaml(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "_installed", lambda module: module != "yaml")
    checks, needed = _run(tmp_path / "w.yml")
    assert checks == [
        ("workflow", "error", f"{tmp_path / 'w.yml'}: cannot read YAML without PyYAML")
    ]
    assert needed == set()


def test_unreadable_config(tmp_path):
    path = tmp_path / "missing.yaml"
    checks, needed = _run(path)
    assert checks == [("workflow", "error", f"{path}: file not found: {path}")]
    assert needed == set()


def test_template_full_list():
    checks, needed = _run(TEMPLATE)
    assert checks == [
        ("workflow", "ok", f"{TEMPLATE} loaded"),
        ("verification", "ok", "formal proof succeeded"),
        (
            "verification",
            "warn",
            "run_simple has no on_failure: a failure of its executor will stop the run "
            "(RunError, outside the proof)",
        ),
        (
            "verification",
            "warn",
            "reviewer 'default': automatically approves every review (approve_all); "
            "this is not a human review. Configure humans.default (interactive, "
            "reject_if_matches...) or Orchestrator(human=...)",
        ),
        ("control examples", "ok", "3/3 as expected"),
    ]
    assert needed == set()


def test_executors_extras_and_keys(tmp_path, monkeypatch):
    cfg = base_config()
    cfg["humans"] = {"default": {"type": "reject_all"}}
    cfg["executors"] = {
        "worker": {"type": "echo", "output_type": "x"},
        "zz_remote": {"type": "openai", "model": "m", "api_key_env": "CHAR_KEY"},
    }
    path = _write(tmp_path, cfg)
    monkeypatch.setattr(doctor, "_installed", lambda module: module != "pydantic")
    checks, needed = _run(path)
    assert checks == [
        ("workflow", "ok", f"{path} loaded"),
        (
            "executor zz_remote",
            "error",
            "variable CHAR_KEY absent or empty: set it (see .env.example) before run; "
            "no request will go out without it",
        ),
        ("orchestrator", "error", "not built: missing extra(s), see above"),
    ]
    assert needed == {"pydantic"}


def test_pydantic_ai_and_output_model(tmp_path, monkeypatch):
    cfg = base_config()
    cfg["humans"] = {"default": {"type": "reject_all"}}
    cfg["executors"] = {"worker": {"type": "pydantic-ai", "model": "openai:m", "output_model": "x"}}
    path = _write(tmp_path, cfg)
    monkeypatch.setattr(doctor, "_installed", lambda module: module not in ("pydantic_ai",))
    checks, needed = _run(path)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    checks, needed = _run(path)
    assert checks[1] == (
        "executor worker",
        "error",
        "variable OPENAI_API_KEY absent or empty: set it (see .env.example) before run; "
        "no request will go out without it",
    )
    assert checks[-1][0] == "orchestrator"
    assert needed == {"pydantic-ai", "pydantic"}


def test_orchestrator_error(tmp_path):
    cfg = base_config()
    cfg["executors"] = {"worker": {"type": "no-such-type"}}
    path = _write(tmp_path, cfg)
    checks, needed = _run(path)
    assert checks[0] == ("workflow", "ok", f"{path} loaded")
    assert checks[1][0:2] == ("orchestrator", "error")
    assert len(checks) == 2 and needed == set()


def test_verify_raising_is_reported(tmp_path, monkeypatch):
    path = _write(tmp_path, base_config() | {"humans": {"default": {"type": "reject_all"}}})

    def boom(self, **kwargs):
        raise ValueError("crashing example")

    monkeypatch.setattr(Orchestrator, "verify", boom)
    checks, _ = _run(path)
    assert checks[-1] == ("verification", "error", "ValueError: crashing example")


def test_failed_proof_with_warnings(tmp_path):
    path = _write(tmp_path, cycle_config())
    checks, needed = _run(path)
    assert checks == [
        ("workflow", "ok", f"{path} loaded"),
        (
            "verification",
            "error",
            f"formal proof failed (non_termination): petri-decide verify {path}",
        ),
        ("verification", "warn", "transition never fireable: finish"),
        ("verification", "warn", "terminal place never reached: done"),
    ]
    assert needed == set()


def test_failed_smoke_examples(tmp_path):
    cfg = base_config()
    cfg["humans"] = {"default": {"type": "reject_all"}}
    cfg["routing"]["examples"] = [
        {"text": "calcul", "expect": "auto"},
        {"text": "calcul", "expect": "manuel"},
    ]
    path = _write(tmp_path, cfg)
    checks, _ = _run(path)
    assert checks[-1] == (
        "control examples",
        "warn",
        "1/2 as expected: see petri-decide verify",
    )


def test_declared_code_and_gliner_router_without_extra(tmp_path, monkeypatch):
    cfg = base_config()
    cfg["humans"] = {"default": {"type": "reject_all"}}
    cfg["routing"]["router"] = {"type": "gliner", "model": "org/model"}
    cfg["routing"]["detectors"] = ["pii", "mine"]
    cfg["detectors"] = {"mine": {"callable": "mod:fn"}}
    path = _write(tmp_path, cfg)
    monkeypatch.setattr(doctor, "_installed", lambda module: module != "gliner2")
    checks, needed = _run(path)
    assert checks == [
        ("workflow", "ok", f"{path} loaded"),
        (
            "detector mine",
            "info",
            "custom detector mod:fn (code imported at load time: trusted file)",
        ),
        (
            "supply chain",
            "warn",
            "router tri: model org/model without revision: a new upload of the repository "
            "changes the model silently; pin it: revision: <40-character commit>",
        ),
        ("orchestrator", "error", "not built: missing extra(s), see above"),
    ]
    assert needed == {"gliner"}
