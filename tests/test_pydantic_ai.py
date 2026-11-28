"""Pydantic AI executor: BaseModel output, retries at zero, request bound."""

import pytest

pytest.importorskip("pydantic_ai")

from pydantic import BaseModel
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from helpers import TEMPLATE
from petri_decide import (
    BudgetExceeded,
    ExecutionError,
    Orchestrator,
    PydanticAIExecutor,
    Task,
)


class Reco(BaseModel):
    reco: str


def structured(messages, info):
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"reco": "B"})])


def invalid(messages, info):
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"autre": 1})])


def view(max_calls=1, errors=()):
    return Task("r", "question", errors=list(errors)).view("t", max_calls)


def test_structured_output_and_usage_is_charged():
    executor = PydanticAIExecutor(FunctionModel(structured), output_type=Reco)
    task, counter = view()
    assert executor(task) == Reco(reco="B")
    assert counter.used == 1


def test_invalid_output_is_an_execution_error():
    with pytest.raises(ExecutionError, match="Exceeded maximum output retries"):
        PydanticAIExecutor(FunctionModel(invalid), output_type=Reco)(view()[0])


def test_tool_loop_is_bounded_by_max_calls():
    requests = []

    def looping(messages, info):
        requests.append(1)
        return ModelResponse(parts=[ToolCallPart("ping", {})])

    def ping() -> str:
        return "pong"

    executor = PydanticAIExecutor(FunctionModel(looping), tools=[ping])
    with pytest.raises(BudgetExceeded, match="request limit reached"):
        executor(view(max_calls=2)[0])
    assert len(requests) == 2


def test_previous_errors_reach_the_model():
    prompts = []

    def capture(messages, info):
        prompts.append(str(messages))
        return ModelResponse(parts=[TextPart("ok")])

    PydanticAIExecutor(FunctionModel(capture))(view(errors=["run_llm: invalide"])[0])
    assert "invalide" in prompts[0]


def test_zero_budget_and_local_model():
    with pytest.raises(BudgetExceeded, match="no model call allowed"):
        PydanticAIExecutor(FunctionModel(structured))(view(max_calls=0)[0])
    local = PydanticAIExecutor("qwen2.5:7b", base_url="http://localhost:11434/v1")
    assert local.describe() == {
        "type": "pydantic-ai",
        "model": "qwen2.5:7b",
        "base_url": "http://localhost:11434/v1",
    }
    assert type(local._agent.model).__name__ == "OpenAIChatModel"
    assert "qwen" in repr(local)


def test_inside_the_orchestrator():
    def text(messages, info):
        return ModelResponse(parts=[TextPart("Offre B")])

    result = Orchestrator(TEMPLATE, executors={"llm": PydanticAIExecutor(FunctionModel(text))}).run(
        "Compare A et B et recommande."
    )
    assert result.path == ("route_llm", "run_llm", "approve")
    assert result.output == "Offre B" and result.calls == 1
