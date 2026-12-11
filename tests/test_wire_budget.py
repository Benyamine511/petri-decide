"""Wire-request budget (pure part, no ``pydantic-ai`` needed)."""

from __future__ import annotations

import importlib
import sys

import pytest

from petri_decide import BudgetExceeded


def _module():
    return importlib.import_module("petri_decide.execution._wire_budget")


def test_reserve_counts_each_request_and_vetoes_the_one_beyond_the_limit():
    budget = _module().WireBudget(2)
    budget.reserve()
    budget.reserve()
    assert budget.used == 2
    with pytest.raises(BudgetExceeded, match=r"wire request limit reached \(2\)"):
        budget.reserve()
    assert budget.used == 2  # the vetoed request is not counted: it was not sent


def test_zero_limit_vetoes_the_first_request():
    budget = _module().WireBudget(0)
    with pytest.raises(BudgetExceeded, match="wire request limit reached"):
        budget.reserve()
    assert budget.used == 0


def test_negative_limit_is_refused():
    with pytest.raises(ValueError, match="limit must be >= 0"):
        _module().WireBudget(-1)


def test_scope_installs_and_restores_the_current_budget():
    mod = _module()
    assert mod.current_budget() is None
    outer, inner = mod.WireBudget(1), mod.WireBudget(2)
    with mod.wire_budget_scope(outer):
        assert mod.current_budget() is outer
        with mod.wire_budget_scope(inner):
            assert mod.current_budget() is inner
        assert mod.current_budget() is outer
    assert mod.current_budget() is None


def test_scope_is_restored_after_an_error():
    mod = _module()
    with pytest.raises(RuntimeError, match="boom"), mod.wire_budget_scope(mod.WireBudget(1)):
        raise RuntimeError("boom")
    assert mod.current_budget() is None


def test_module_imports_without_pydantic_ai(monkeypatch):
    """The core never needs the extra: importing the module must not import pydantic_ai."""
    monkeypatch.setitem(sys.modules, "pydantic_ai", None)
    monkeypatch.delitem(sys.modules, "petri_decide.execution._wire_budget", raising=False)
    mod = importlib.import_module("petri_decide.execution._wire_budget")
    assert mod.WireBudget(1).limit == 1


def test_pyproject_requires_a_pydantic_ai_that_has_get_wrapper_model():
    from pathlib import Path

    text = (Path(__file__).parent.parent / "pyproject.toml").read_text(encoding="utf-8")
    assert 'pydantic-ai = ["pydantic-ai-slim[openai]>=2.64"]' in text


def test_missing_extra_keeps_the_usual_module_not_found_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "pydantic_ai", None)
    with pytest.raises(ImportError, match="pydantic_ai"):
        _module().require_wrapper_api()


def test_pydantic_ai_without_model_fallback_is_refused(monkeypatch):
    """2.62 and 2.63 have ``get_wrapper_model`` but not ``ModelFallback`` (2.64): refused."""
    from petri_decide.errors import ConfigError

    capabilities = importlib.import_module("pydantic_ai.capabilities")
    monkeypatch.delattr(capabilities, "ModelFallback")
    with pytest.raises(ConfigError, match=r"pydantic-ai >= 2\.64"):
        _module().require_wrapper_api()


def test_the_documented_floor_is_the_one_checked_at_runtime():
    from pathlib import Path

    mod = _module()
    pyproject = (Path(__file__).parent.parent / "pyproject.toml").read_text(encoding="utf-8")
    assert f'pydantic-ai-slim[openai]>={mod.MIN_PYDANTIC_AI}"' in pyproject
