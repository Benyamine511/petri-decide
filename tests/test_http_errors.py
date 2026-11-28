"""Phase 4: common HTTP errors translated and explained in both executors.

Before 0.4: ``OpenAICompatible`` only said "HTTP 401 depuis URL" and
``PydanticAIExecutor`` "ModelHTTPError: status_code: 401, model_name: m, body: {…}"
(response body included), without saying what to check.
"""

from __future__ import annotations

import pytest

from fake_openai import FakeOpenAI
from petri_decide import ExecutionError, OpenAICompatible, Task
from petri_decide.execution.http_errors import explain_http_error

KEY = "sk-test-0123456789"

CASES = [
    (401, "API key refused; check the variable PD_KEY"),
    (403, "access denied"),
    (404, "model 'mon-modele' or address not found; check model and base_url"),
    (422, "model 'mon-modele' unknown to this server or setting not supported"),
    (400, "request refused"),
    (429, "quota or rate limit reached"),
    (500, "provider server error"),
    (503, "provider server error"),
]


def view():
    return Task("r", "question").view("t", 1)[0]


@pytest.mark.parametrize(("status", "expected"), CASES)
def test_explanations(status, expected):
    message = explain_http_error(status, url="http://x/v1", model="mon-modele", key_env="PD_KEY")
    assert message.startswith(f"HTTP {status} from http://x/v1: ")
    assert expected in message


def test_401_without_any_key_says_to_declare_one():
    message = explain_http_error(401, url=None, model="m")
    assert "no key sent" in message and "api_key_env" in message


def test_unknown_status_stays_short():
    assert explain_http_error(418, url="http://x", model="m") == "HTTP 418 from http://x"


@pytest.mark.parametrize(("status", "expected"), CASES)
def test_openai_compatible_explains(monkeypatch, status, expected):
    monkeypatch.setenv("PD_KEY", KEY)
    with FakeOpenAI(status=status) as server:
        executor = OpenAICompatible("mon-modele", base_url=server.base_url, api_key_env="PD_KEY")
        with pytest.raises(ExecutionError, match=f"HTTP {status}") as info:
            executor(view())
    message = str(info.value)
    assert expected in message and KEY not in message and "erreur serveur" not in message


@pytest.mark.parametrize(("status", "expected"), CASES)
def test_pydantic_ai_explains(monkeypatch, status, expected):
    pytest.importorskip("pydantic_ai")
    from petri_decide import PydanticAIExecutor

    monkeypatch.setenv("PD_KEY", KEY)
    with FakeOpenAI(status=status) as server:
        executor = PydanticAIExecutor("mon-modele", base_url=server.base_url, api_key_env="PD_KEY")
        with pytest.raises(ExecutionError, match=f"HTTP {status}") as info:
            executor(view())
    message = str(info.value)
    assert message.startswith(f"HTTP {status} from {server.base_url}: ")
    assert expected in message
    assert KEY not in message and "body" not in message and "erreur serveur" not in message


def test_401_with_a_direct_key_does_not_talk_about_a_variable():
    """Key passed as ``api_key`` (no variable): the message does not mention a "variable"."""
    message = explain_http_error(401, url="https://x/v1", model="m", key_env="api_key")
    assert "check the key passed in api_key" in message and "variable api_key" not in message


def test_403_mentions_an_invalid_key():
    """Real revalidation (phase 4): Scaleway answers 403, not 401, to an invalid key."""
    message = explain_http_error(403, url="https://x/v1", model="m", key_env="SCW_SECRET_KEY")
    assert "check the variable SCW_SECRET_KEY: invalid key" in message
    assert "no rights on the model 'm'" in message
