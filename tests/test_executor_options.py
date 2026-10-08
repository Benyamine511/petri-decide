"""Phase 4 : même sémantique de ``timeout`` et mêmes noms de réglages dans les deux exécutants.

Avant 0.4 : ``PydanticAIExecutor`` n'avait aucune échéance par défaut (jusqu'à 600 s par
requête, défaut du SDK OpenAI) et son ``timeout`` (0.3.1) s'appliquait à chaque requête,
alors que celui d'``OpenAICompatible`` est une échéance totale de 60 s. Les noms
différaient (``system``/``instructions``, ``output_model``/``output_type``,
``extra_body``/``settings``) ; les anciens noms restent des alias.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
from pydantic import BaseModel

from petri_decide import ConfigError, ExecutionError, OpenAICompatible, Task
from petri_decide.execution.factory import build_executor

pytest.importorskip("pydantic_ai")

from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from petri_decide import PydanticAIExecutor


class Sortie(BaseModel):
    reco: str


def view():
    return Task("r", "question").view("t", 1)[0]


def test_same_default_timeout_in_both_executors():
    assert OpenAICompatible("m").timeout == 60.0
    assert PydanticAIExecutor(FunctionModel(lambda m, i: None)).timeout == 60.0


def test_pydantic_ai_timeout_is_a_total_deadline():
    async def slow(messages, info):
        await asyncio.sleep(2)
        return ModelResponse(parts=[TextPart("trop tard")])

    executor = PydanticAIExecutor(FunctionModel(slow), timeout=0.2)
    start = time.monotonic()
    with pytest.raises(ExecutionError, match=r"total deadline exceeded \(0\.2 s\)"):
        executor(view())
    assert time.monotonic() - start < 1.5


def test_timeout_none_disables_the_deadline():
    assert OpenAICompatible("m", timeout=None).timeout is None
    executor = PydanticAIExecutor(
        FunctionModel(lambda m, i: ModelResponse(parts=[TextPart("ok")])), timeout=None
    )
    assert executor.timeout is None and executor(view()) == "ok"


@pytest.mark.parametrize("bad", [0, -1, "30", True])
def test_invalid_timeout(bad):
    with pytest.raises(ValueError, match="timeout"):
        OpenAICompatible("m", timeout=bad)
    with pytest.raises(ValueError, match="timeout"):
        PydanticAIExecutor(FunctionModel(lambda m, i: None), timeout=bad)


def test_openai_new_names_and_aliases():
    new = OpenAICompatible("m", instructions="Sois bref.", output_type=Sortie, settings={"seed": 1})
    old = OpenAICompatible("m", system="Sois bref.", output_model=Sortie, extra_body={"seed": 1})
    for executor in (new, old):
        assert executor.instructions == executor.system == "Sois bref."
        assert executor.output_type is executor.output_model is Sortie
        assert executor.settings == executor.extra_body == {"seed": 1}
    assert new._messages(view()) == old._messages(view())


@pytest.mark.parametrize(
    "kwargs",
    [
        {"instructions": "a", "system": "b"},
        {"output_type": Sortie, "output_model": Sortie},
        {"settings": {}, "extra_body": {}},
    ],
)
def test_openai_new_and_old_name_together_is_an_error(kwargs):
    with pytest.raises(ValueError, match="same setting"):
        OpenAICompatible("m", **kwargs)


def test_pydantic_ai_aliases():
    seen = []

    def model(messages, info):
        seen.append(info.instructions)
        return ModelResponse(parts=[TextPart('{"reco": "B"}')])

    executor = PydanticAIExecutor(FunctionModel(model), system="Sois bref.")
    assert executor.instructions == "Sois bref."
    executor(view())
    assert seen == ["Sois bref."]
    assert PydanticAIExecutor(FunctionModel(model), output_model=Sortie).output_type is Sortie
    with pytest.raises(ValueError, match="same setting"):
        PydanticAIExecutor(FunctionModel(model), output_type=Sortie, output_model=Sortie)


def test_yaml_accepts_the_same_names_for_both_executors(tmp_path):
    (tmp_path / "modeles.py").write_text(
        "from pydantic import BaseModel\n\nclass S(BaseModel):\n    reco: str\n", encoding="utf-8"
    )
    common = {
        "model": "m",
        "base_url": "http://x/v1",
        "instructions": "Bref.",
        "output_type": "modeles:S",
        "settings": {"seed": 2},
        "timeout": 30,
    }
    openai = build_executor("o", {"type": "openai", **common}, tmp_path)
    agent = build_executor("a", {"type": "pydantic-ai", **common}, tmp_path)
    assert openai.instructions == agent.instructions == "Bref."
    assert openai.output_type.__name__ == agent.output_type.__name__ == "S"
    assert openai.settings == {"seed": 2} and agent.model_settings == {"seed": 2}
    assert openai.timeout == agent.timeout == 30.0
    legacy = build_executor(
        "o",
        {"type": "openai", "model": "m", "system": "Bref.", "extra_body": {"seed": 2}},
        tmp_path,
    )
    assert legacy.instructions == "Bref." and legacy.settings == {"seed": 2}
    no_deadline = build_executor(
        "a",
        {"type": "pydantic-ai", "model": "m", "base_url": "http://x/v1", "timeout": None},
        tmp_path,
    )
    assert no_deadline.timeout is None


@pytest.mark.parametrize(
    "spec",
    [
        {"type": "openai", "model": "m", "system": "a", "instructions": "b"},
        {"type": "openai", "model": "m", "settings": {}, "extra_body": {}},
        {
            "type": "pydantic-ai",
            "model": "m",
            "base_url": "http://x/v1",
            "system": "a",
            "instructions": "b",
        },
    ],
)
def test_yaml_new_and_old_name_together_is_an_error(spec):
    with pytest.raises(ConfigError, match="same setting"):
        build_executor("e", spec, Path())
