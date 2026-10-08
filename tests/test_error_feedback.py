"""Phase 3, point 14 c : le prompt de la tentative suivante ne contient pas l'erreur brute.

Avant 0.3.1, ``task.errors`` était recopié tel quel dans le prompt : corps de la réponse
HTTP d'une erreur de serveur (PydanticAI), URL du serveur, caractères de contrôle,
longueur illimitée, tous les échecs depuis le début du run.
"""

from __future__ import annotations

import pytest

from fake_openai import FakeOpenAI
from helpers import TEMPLATE
from petri_decide import OpenAICompatible, Orchestrator

COMPLEX = "Compare les offres A et B et recommande la meilleure."


def test_server_errors_are_reduced_to_their_status():
    from petri_decide.execution.feedback import summarize_errors

    raw = (
        "run_llm: ExecutionError: ModelHTTPError: status_code: 403, model_name: m, "
        "body: {'error': {'message': 'quota dépassé pour le compte interne 1234'}}"
    )
    assert summarize_errors([raw]) == "- erreur du serveur (HTTP 403)"
    assert summarize_errors(["run_llm: ExecutionError: HTTP 502 depuis http://10.0.0.5/v1"]) == (
        "- erreur du serveur (HTTP 502)"
    )
    unreachable = "run_llm: ExecutionError: serveur injoignable (URLError: [Errno 111] refused)"
    assert summarize_errors([unreachable]) == "- serveur injoignable"


def test_useful_errors_are_kept_but_cleaned_and_bounded():
    from petri_decide.execution.feedback import summarize_errors

    errors = [
        "run_llm: ExecutionError: un",
        "run_llm: ExecutionError: deux",
        "run_llm: ExecutionError: sortie non conforme à Reco : reco: Field required",
        "run_llm: ExecutionError: voir https://interne.exemple/x\x1b[31m" + "z" * 500,
    ]
    lines = summarize_errors(errors).splitlines()
    assert len(lines) == 3 and "un" not in lines[0]
    assert lines[1] == "- ExecutionError: sortie non conforme à Reco : reco: Field required"
    assert "https://" not in lines[2] and "\x1b" not in lines[2]
    assert len(lines[2]) <= 202 and lines[2].endswith("…")


def _second_user_message(server):
    return server.requests[1]["body"]["messages"][-1]["content"]


def test_openai_compatible_retry_prompt_has_no_raw_error():
    with FakeOpenAI(status=403) as server:
        executor = OpenAICompatible("m", base_url=server.base_url)
        Orchestrator(TEMPLATE, executors={"llm": executor}).run(COMPLEX)
    prompt = _second_user_message(server)
    assert "erreur du serveur (HTTP 403)" in prompt
    assert "127.0.0.1" not in prompt


def test_pydantic_ai_retry_prompt_has_no_raw_server_body():
    pytest.importorskip("pydantic_ai")
    from petri_decide import PydanticAIExecutor

    with FakeOpenAI(status=500) as server:
        executor = PydanticAIExecutor("m", base_url=server.base_url)
        Orchestrator(TEMPLATE, executors={"llm": executor}).run(COMPLEX)
    prompt = _second_user_message(server)
    assert "erreur du serveur (HTTP 500)" in prompt
    assert "erreur serveur" not in prompt and "body" not in prompt
