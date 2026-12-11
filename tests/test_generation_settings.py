"""Phase 3, item 18: optional generation settings in both executors.

In 0.3.0: ``OpenAICompatible`` always sent ``temperature`` and allowed neither
``max_tokens`` nor extra fields; ``PydanticAIExecutor`` accepted no setting, while the
documentation promised ``settings={"timeout": ...}``. The defaults are unchanged (nothing
new is sent if nothing is set).
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from fake_openai import FakeOpenAI
from petri_decide import ConfigError, ExecutionError, OpenAICompatible, Task
from petri_decide.execution.factory import build_executor


def view(max_calls=1):
    return Task("r", "question").view("t", max_calls)[0]


# -- OpenAICompatible ------------------------------------------------------------------


def test_openai_defaults_unchanged():
    with FakeOpenAI() as server:
        OpenAICompatible("m", base_url=server.base_url)(view())
    body = server.requests[0]["body"]
    assert body["temperature"] == 0.0 and "max_tokens" not in body
    assert set(body) == {"model", "messages", "temperature"}


def test_openai_optional_settings_are_sent():
    with FakeOpenAI() as server:
        OpenAICompatible(
            "m",
            base_url=server.base_url,
            temperature=None,
            max_tokens=256,
            extra_body={"top_p": 0.9, "seed": 7},
        )(view())
    body = server.requests[0]["body"]
    assert "temperature" not in body
    assert body["max_tokens"] == 256 and body["top_p"] == 0.9 and body["seed"] == 7


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"max_tokens": 0}, "max_tokens"),
        ({"max_tokens": 1.5}, "max_tokens"),
        ({"temperature": -1}, "temperature"),
        ({"extra_body": {"messages": []}}, "extra_body"),
        ({"extra_body": {"max_tokens": 5}}, "dedicated parameters"),
    ],
)
def test_openai_invalid_settings(kwargs, message):
    with pytest.raises(ValueError, match=message):
        OpenAICompatible("m", **kwargs)


# -- PydanticAIExecutor ------------------------------------------------------------------

pydantic_ai = pytest.importorskip("pydantic_ai")


def test_pydantic_ai_settings_are_passed_to_the_model():
    from pydantic_ai.messages import ModelResponse, TextPart
    from pydantic_ai.models.function import FunctionModel

    from petri_decide import PydanticAIExecutor

    seen = []

    def model(messages, info):
        seen.append(info.model_settings)
        return ModelResponse(parts=[TextPart("ok")])

    assert PydanticAIExecutor(FunctionModel(model))(view()) == "ok"
    executor = PydanticAIExecutor(
        FunctionModel(model), temperature=0.2, max_tokens=64, timeout=30, settings={"seed": 3}
    )
    assert executor(view()) == "ok"
    # default: no setting passed but max_retries 0 (0.8.1: no hidden SDK retry under the
    # wire-request cap, see test_audit_081_pydantic_ai_retries)
    assert seen[0] == {"max_retries": 0}
    # 0.4: timeout is the total deadline of the call (like OpenAICompatible), plus a
    # per-request setting passed to the model (see test_pydantic_ai_total_deadline).
    assert seen[1] == {"temperature": 0.2, "max_tokens": 64, "seed": 3, "max_retries": 0}
    assert executor.timeout == 30.0


def test_pydantic_ai_settings_reach_the_http_request():
    from petri_decide import PydanticAIExecutor

    with FakeOpenAI() as server:
        PydanticAIExecutor("m", base_url=server.base_url)(view())
        PydanticAIExecutor("m", base_url=server.base_url, temperature=0.1, max_tokens=99)(view())
    default, tuned = (r["body"] for r in server.requests)
    assert not {"max_tokens", "max_completion_tokens", "temperature"} & set(default)
    # Pydantic AI traduit max_tokens en max_completion_tokens (API OpenAI actuelle).
    assert tuned.get("max_completion_tokens", tuned.get("max_tokens")) == 99
    assert tuned["temperature"] == 0.1


def test_pydantic_ai_timeout_is_a_clear_execution_error():
    from petri_decide import PydanticAIExecutor

    with FakeOpenAI(delay=1.5) as server:
        executor = PydanticAIExecutor("m", base_url=server.base_url, settings={"timeout": 0.3})
        task_view = view()
        start = time.monotonic()
        with pytest.raises(ExecutionError, match=r"deadline exceeded \(0\.3 s\)"):
            executor(task_view)
        assert time.monotonic() - start < 1.4
    assert task_view.calls_used == 1  # the request went out: it is counted


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"timeout": 0}, "timeout"),
        ({"max_tokens": 0}, "max_tokens"),
        ({"temperature": 0.5, "settings": {"temperature": 0.1}}, "twice"),
    ],
)
def test_pydantic_ai_invalid_settings(kwargs, message):
    from pydantic_ai.models.test import TestModel

    from petri_decide import PydanticAIExecutor

    with pytest.raises(ValueError, match=message):
        PydanticAIExecutor(TestModel(), **kwargs)


# -- configuration YAML --------------------------------------------------------------------


def test_yaml_keys_for_both_executors():
    openai = build_executor(
        "llm",
        {"type": "openai", "model": "m", "max_tokens": 128, "extra_body": {"top_p": 0.5}},
        Path(),
    )
    assert openai.max_tokens == 128 and openai.extra_body == {"top_p": 0.5}
    agent = build_executor(
        "agent",
        {
            "type": "pydantic-ai",
            "model": "m",
            "base_url": "https://x/v1",
            "timeout": 20,
            "temperature": 0,
            "settings": {"seed": 1},
        },
        Path(),
    )
    assert agent.model_settings == {"seed": 1, "temperature": 0}
    assert agent.timeout == 20.0  # total deadline (0.4)
    legacy = build_executor("llm", {"type": "openai", "model": "m", "timeout": "30"}, Path())
    assert legacy.timeout == 30.0  # "30" is still accepted as before


@pytest.mark.parametrize(
    "spec",
    [
        {"type": "openai", "model": "m", "max_tokens": "beaucoup"},
        {"type": "openai", "model": "m", "max_tokens": 0},
        {"type": "openai", "model": "m", "extra_body": [1]},
        {"type": "pydantic-ai", "model": "m", "base_url": "https://x/v1", "settings": "x"},
    ],
)
def test_yaml_invalid_settings_are_config_errors(spec):
    with pytest.raises(ConfigError, match=r"executors\.e"):
        build_executor("e", spec, Path())


def test_pydantic_ai_unreachable_server_is_a_clear_execution_error():
    from petri_decide import PydanticAIExecutor

    with pytest.raises(ExecutionError, match=r"unreachable server \(http://127\.0\.0\.1:9/v1\)"):
        # Windows retries a refused local connection for about 2 s: a longer deadline.
        PydanticAIExecutor("m", base_url="http://127.0.0.1:9/v1", timeout=10)(view())
