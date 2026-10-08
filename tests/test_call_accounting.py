"""I5 (a) : les requêtes réellement envoyées au modèle sont comptées, même en cas d'échec,
et le SDK OpenAI ne fait plus de nouvelles tentatives cachées.

Avant 0.3.1 : ``PydanticAIExecutor`` ne comptait l'usage qu'en cas de succès
(``result.calls == 0`` et ``execution_failed.calls == 0`` après de vraies requêtes), et
le client OpenAI gardait ``max_retries=2`` (jusqu'à 3 requêtes HTTP par requête modèle).
"""

from __future__ import annotations

import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from fake_openai import FakeOpenAI
from helpers import TEMPLATE
from petri_decide import (
    BudgetExceeded,
    ExecutionError,
    MemoryAuditSink,
    Orchestrator,
    PydanticAIExecutor,
    Task,
)

COMPLEX = "Compare A et B et recommande la meilleure."


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("OPENAI_API_KEY", "OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MY_KEY", "sk-test-0001")


def _view(max_calls=1):
    return Task("r", "question").view("t", max_calls)


@pytest.mark.parametrize("status", [500, 429, 401])
def test_failed_request_is_counted_and_not_retried_by_the_sdk(status):
    with FakeOpenAI(status=status) as server:
        executor = PydanticAIExecutor("m", base_url=server.base_url, api_key_env="MY_KEY")
        view, counter = _view(max_calls=3)
        with pytest.raises(ExecutionError):
            executor(view)
    assert len(server.requests) == 1  # max_retries=0 : aucune tentative cachée
    assert counter.used == 1


def test_successful_call_counts_http_requests():
    with FakeOpenAI() as server:
        view, counter = _view()
        PydanticAIExecutor("m", base_url=server.base_url, api_key_env="MY_KEY")(view)
    assert counter.used == len(server.requests) == 1


def test_openai_model_by_name_uses_the_same_guarantees(monkeypatch):
    """``openai:...`` sans option de clé : OPENAI_API_KEY relue à chaque appel, pas de
    nouvelle tentative cachée, requêtes comptées."""
    with FakeOpenAI(status=500) as server:
        monkeypatch.setenv("OPENAI_BASE_URL", server.base_url)
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test-0002")
        view, counter = _view(max_calls=2)
        with pytest.raises(ExecutionError):
            PydanticAIExecutor("openai:gpt-x")(view)
    assert server.auths == ["Bearer sk-test-0002"]
    assert counter.used == 1


def test_run_counts_the_requests_of_failed_attempts():
    """Deux tentatives (relance par le réseau) contre un serveur en panne."""
    audit = MemoryAuditSink()
    with FakeOpenAI(status=500) as server:
        executor = PydanticAIExecutor("m", base_url=server.base_url, api_key_env="MY_KEY")
        result = Orchestrator(TEMPLATE, executors={"llm": executor}, audit=audit).run(COMPLEX)
    failed = [e.calls for e in audit.events if e.kind == "execution_failed"]
    assert len(server.requests) == 2
    assert result.calls == 2 and failed == [1, 1]


def test_tool_loop_over_budget_is_counted():
    """Scénario r12 : un agent qui boucle sur un outil dépasse max_calls."""
    requests = []

    def looping(messages, info):
        requests.append(1)
        return ModelResponse(parts=[ToolCallPart("ping", {})])

    def ping() -> str:
        return "pong"

    audit = MemoryAuditSink()
    executor = PydanticAIExecutor(FunctionModel(looping), tools=[ping])
    result = Orchestrator(TEMPLATE, executors={"llm": executor}, audit=audit).run(COMPLEX)
    failed = [e.calls for e in audit.events if e.kind == "execution_failed"]
    assert result.calls == len(requests) == 2
    assert failed == [1, 1]


def test_record_counts_beyond_the_limit_then_raises():
    view, counter = _view(max_calls=2)
    view.record(1)
    with pytest.raises(BudgetExceeded):
        view.record(2)
    assert counter.used == 3 and view.calls_used == 3
    with pytest.raises(ValueError):
        view.record(-1)
