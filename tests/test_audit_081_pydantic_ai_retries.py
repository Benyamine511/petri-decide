"""0.8.1, external audit of 0.8.0, point 1: ``settings={"max_retries": N}`` bypassed the cap.

Pydantic AI forwards ``ModelSettings["max_retries"]`` to the provider SDK (a per-request
copy of the OpenAI / Anthropic / Groq client, the Google and Cohere request options). Those
retries happen **under** the ``WrapperModel`` of the wire-request cap: with
``settings={"max_retries": 3}`` and ``max_calls=1``, the server received 4 requests, the
last three never vetoed. Now:

* an explicit ``max_retries`` other than ``0`` is refused at construction
  (:class:`~petri_decide.errors.ConfigError`): retries go through the net;
* without it, ``max_retries: 0`` is sent with every request, so the SDK of a model object
  makes no hidden retry either (its client's own ``max_retries`` is overridden).
"""

from __future__ import annotations

import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from fake_openai import FakeOpenAI
from petri_decide import ConfigError, ExecutionError, PydanticAIExecutor, Task


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("OPENAI_API_KEY", "OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)


def _view(max_calls=1):
    return Task("r", "question").view("t", max_calls)


@pytest.mark.parametrize("retries", [1, 3, True, "2", None, -1, 1.0])
def test_explicit_max_retries_other_than_zero_is_refused(retries):
    with pytest.raises(ConfigError, match="max_retries"):
        PydanticAIExecutor(
            "m", base_url="http://127.0.0.1:9/v1", settings={"max_retries": retries}
        )


def test_max_retries_three_no_longer_sends_more_than_max_calls():
    """The audit reproducer: refused before any request; the server receives nothing."""
    with FakeOpenAI(status=500) as server:
        with pytest.raises(ConfigError, match="max_retries"):
            PydanticAIExecutor("m", base_url=server.base_url, settings={"max_retries": 3})
    assert server.requests == []


def test_explicit_zero_is_accepted_and_sends_one_request():
    with FakeOpenAI(status=500) as server:
        executor = PydanticAIExecutor("m", base_url=server.base_url, settings={"max_retries": 0})
        view, counter = _view(max_calls=1)
        with pytest.raises(ExecutionError, match="HTTP 500"):
            executor(view)
    assert len(server.requests) == 1
    assert counter.used == 1


def test_a_model_object_with_sdk_retries_makes_no_hidden_retry():
    """A model object whose OpenAI client keeps the SDK default (max_retries=2): the
    executor now sends ``max_retries: 0`` with each request, so a failing server sees one
    request, not three (in 0.8.0: 3 requests, 1 counted by the cap)."""
    from openai import AsyncOpenAI
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai import OpenAIProvider

    with FakeOpenAI(status=500) as server:
        client = AsyncOpenAI(base_url=server.base_url, api_key="sk-test-0003")
        assert client.max_retries == 2  # the SDK default the audit relied on
        model = OpenAIChatModel("m", provider=OpenAIProvider(openai_client=client))
        view, counter = _view(max_calls=1)
        with pytest.raises(ExecutionError):
            PydanticAIExecutor(model)(view)
    assert len(server.requests) == 1
    assert counter.used == 1


def test_max_retries_zero_is_sent_to_the_model_by_default():
    seen = []

    def model(messages, info):
        seen.append(dict(info.model_settings or {}))
        return ModelResponse(parts=[TextPart("ok")])

    assert PydanticAIExecutor(FunctionModel(model))(_view()[0]) == "ok"
    assert seen == [{"max_retries": 0}]
    # The settings the user declared are unchanged (provenance, repr).
    executor = PydanticAIExecutor(FunctionModel(model), settings={"seed": 3})
    assert executor.model_settings == {"seed": 3}
    executor(_view()[0])
    assert seen[-1] == {"seed": 3, "max_retries": 0}
