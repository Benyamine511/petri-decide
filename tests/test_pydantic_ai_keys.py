"""I6 : PydanticAIExecutor relit ``api_key_env`` à chaque appel, avec ou sans ``base_url``,
et refuse clairement une variable absente (jamais de clé de remplacement silencieuse).

Avant 0.3.1 : la clé était lue une seule fois à la construction (la rotation était
ignorée), ``api_key_env`` était ignoré sans ``base_url``, et une variable absente
envoyait la clé ``"none"``.
"""

from __future__ import annotations

import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai.models.function import FunctionModel

from fake_openai import FakeOpenAI
from helpers import TEMPLATE
from petri_decide import ConfigError, ExecutionError, Orchestrator, PydanticAIExecutor, Task

OLD, NEW = "sk-test-ancienne-0001", "sk-test-nouvelle-0002"


def view(max_calls=1):
    return Task("r", "question").view("t", max_calls)[0]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "MY_KEY"):
        monkeypatch.delenv(name, raising=False)


def test_key_rotation_is_seen_on_the_next_call(monkeypatch):
    with FakeOpenAI() as server:
        monkeypatch.setenv("MY_KEY", OLD)
        executor = PydanticAIExecutor("m", base_url=server.base_url, api_key_env="MY_KEY")
        assert executor(view()) == "ok"
        monkeypatch.setenv("MY_KEY", NEW)
        assert executor(view()) == "ok"
    assert server.auths == [f"Bearer {OLD}", f"Bearer {NEW}"]


def test_api_key_env_is_used_without_base_url(monkeypatch):
    with FakeOpenAI() as server:
        # Point d'accès par défaut du SDK redirigé vers le faux serveur ; pas d'OPENAI_API_KEY.
        monkeypatch.setenv("OPENAI_BASE_URL", server.base_url)
        monkeypatch.setenv("MY_KEY", OLD)
        for name in ("openai:gpt-x", "gpt-x"):
            assert PydanticAIExecutor(name, api_key_env="MY_KEY")(view()) == "ok"
    assert server.auths == [f"Bearer {OLD}"] * 2
    assert [r["body"]["model"] for r in server.requests] == ["gpt-x", "gpt-x"]


@pytest.mark.parametrize("value", [None, ""])
def test_missing_variable_fails_clearly_without_sending(monkeypatch, value):
    with FakeOpenAI() as server:
        if value is not None:
            monkeypatch.setenv("MY_KEY", value)
        executor = PydanticAIExecutor("m", base_url=server.base_url, api_key_env="MY_KEY")
        with pytest.raises(ExecutionError, match="MY_KEY absente ou vide") as info:
            executor(view())
        assert "définissez" in str(info.value)
    assert server.requests == []  # aucune clé « none » envoyée


def test_invalid_key_fails_then_valid_key_succeeds_without_leaking(monkeypatch):
    with FakeOpenAI(valid_keys={NEW}) as server:
        monkeypatch.setenv("MY_KEY", OLD)
        executor = PydanticAIExecutor("m", base_url=server.base_url, api_key_env="MY_KEY")
        with pytest.raises(ExecutionError) as info:
            executor(view())
        assert OLD not in str(info.value)
        monkeypatch.setenv("MY_KEY", NEW)
        assert executor(view()) == "ok"
    assert server.auths == [f"Bearer {OLD}", f"Bearer {NEW}"]


def test_missing_key_in_a_run_takes_the_failure_path(monkeypatch):
    with FakeOpenAI() as server:
        executor = PydanticAIExecutor("m", base_url=server.base_url, api_key_env="MY_KEY")
        result = Orchestrator(TEMPLATE, executors={"llm": executor}).run(
            "Compare A et B et recommande."
        )
    assert result.path[:2] == ("route_llm", "llm_failed")
    assert any("MY_KEY" in e for e in result.errors)
    assert server.requests == []


def test_static_key_and_keyless_local_server():
    with FakeOpenAI() as server:
        assert PydanticAIExecutor("m", base_url=server.base_url, api_key=OLD)(view()) == "ok"
        assert PydanticAIExecutor("m", base_url=server.base_url)(view()) == "ok"
    assert server.auths == [f"Bearer {OLD}", "Bearer none"]


def test_key_options_that_cannot_apply_are_refused():
    with pytest.raises(ConfigError, match="OpenAI ou compatibles"):
        PydanticAIExecutor("anthropic:claude-x", api_key_env="MY_KEY")
    with pytest.raises(ConfigError, match="objet modèle"):
        PydanticAIExecutor(FunctionModel(lambda m, i: None), api_key_env="MY_KEY")
