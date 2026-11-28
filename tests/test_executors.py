"""Executor contract: immutable view, call budget, secrets, factory."""

from dataclasses import FrozenInstanceError

import pytest

from petri_decide import BudgetExceeded, ConfigError, PythonExecutor, Secret, Task
from petri_decide.execution import EchoExecutor, build_executor, redact, resolve_secret


def test_view_is_read_only():
    view, _ = Task("r", "texte", {"k": 1}).view("t", 1)
    with pytest.raises(TypeError, match="does not support item assignment"):
        view.data["k"] = 2
    with pytest.raises(FrozenInstanceError, match="cannot assign to field"):
        view.text = "autre"


def test_charge_enforces_max_calls():
    view, counter = Task("r", "t").view("x", 2)
    view.charge()
    view.charge()
    with pytest.raises(BudgetExceeded, match=r"call budget exceeded \(3 > 2\)"):
        view.charge()
    assert counter.used == 2 == view.calls_used
    with pytest.raises(ValueError, match="n must be positive"):
        view.charge(-1)


def test_secret_is_never_shown():
    secret = Secret("sk-123")
    assert repr(secret) == str(secret) == "Secret('***')"
    assert secret.reveal() == "sk-123"
    assert secret == Secret("sk-123") and hash(secret) == hash(Secret("sk-123"))
    with pytest.raises(ValueError, match="empty secret"):
        Secret("")
    assert redact("clé sk-123 ici", secret, None) == "clé *** ici"


def test_secret_env_is_read_at_call_time(monkeypatch):
    monkeypatch.delenv("PD_TEST_KEY", raising=False)
    assert resolve_secret(None, "PD_TEST_KEY") is None
    monkeypatch.setenv("PD_TEST_KEY", "abc")
    assert resolve_secret(None, "PD_TEST_KEY") == Secret("abc")
    assert resolve_secret("direct", None) == Secret("direct")
    assert resolve_secret(None, None) is None


def test_python_executor(tmp_path):
    (tmp_path / "mod_exec.py").write_text(
        "CONST = 3\n\ndef upper(task):\n    return task.text.upper()\n"
    )
    view, _ = Task("r", "abc").view("t", 0)
    assert PythonExecutor("mod_exec:upper", tmp_path)(view) == "ABC"
    assert PythonExecutor("mod_exec:upper", tmp_path).describe()["callable"] == "mod_exec:upper"
    for path, message in (
        ("sansdeuxpoints", "invalid"),
        ("module_absent_xyz:f", "not found"),
        ("mod_exec:absent", "not found"),
        ("mod_exec:CONST", "callable"),
    ):
        with pytest.raises(ConfigError, match=message):
            PythonExecutor(path, tmp_path)


def test_build_executor(tmp_path):
    (tmp_path / "models_mod.py").write_text(
        "from pydantic import BaseModel\nclass Out(BaseModel):\n    x: int\n"
    )
    assert isinstance(build_executor("e", {"type": "echo"}, tmp_path), EchoExecutor)
    openai = build_executor(
        "e", {"type": "openai", "model": "m", "output_model": "models_mod:Out"}, tmp_path
    )
    assert openai.output_model.__name__ == "Out"
    pai = build_executor(
        "e", {"type": "pydantic-ai", "model": "qwen", "base_url": "http://localhost:1/v1"}, tmp_path
    )
    assert pai.describe()["model"] == "qwen"
    for spec, message in (
        ({"type": "magic"}, "unknown"),
        ({"type": "echo", "x": 1}, "unknown"),
        ({"type": "python"}, "callable"),
        ({"type": "openai"}, "model"),
        ({"type": "openai", "model": "m", "output_model": 3}, "Class"),
    ):
        with pytest.raises(ConfigError, match=message):
            build_executor("e", spec, tmp_path)
