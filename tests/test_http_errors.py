"""Phase 4 : erreurs HTTP courantes traduites et expliquées dans les deux exécutants.

Avant 0.4 : ``OpenAICompatible`` disait seulement « HTTP 401 depuis URL » et
``PydanticAIExecutor`` « ModelHTTPError: status_code: 401, model_name: m, body: {…} »
(corps de la réponse compris), sans indiquer quoi vérifier.
"""

from __future__ import annotations

import pytest

from fake_openai import FakeOpenAI
from petri_decide import ExecutionError, OpenAICompatible, Task
from petri_decide.execution.http_errors import explain_http_error

KEY = "sk-test-0123456789"

CASES = [
    (401, "clé d'API refusée ; vérifiez la variable PD_KEY"),
    (403, "accès refusé"),
    (404, "modèle 'mon-modele' ou adresse introuvable ; vérifiez model et base_url"),
    (422, "modèle 'mon-modele' inconnu de ce serveur ou réglage non pris en charge"),
    (400, "requête refusée"),
    (429, "quota ou limite de débit atteint"),
    (500, "erreur du serveur du fournisseur"),
    (503, "erreur du serveur du fournisseur"),
]


def view():
    return Task("r", "question").view("t", 1)[0]


@pytest.mark.parametrize(("status", "expected"), CASES)
def test_explanations(status, expected):
    message = explain_http_error(status, url="http://x/v1", model="mon-modele", key_env="PD_KEY")
    assert message.startswith(f"HTTP {status} depuis http://x/v1 : ")
    assert expected in message


def test_401_without_any_key_says_to_declare_one():
    message = explain_http_error(401, url=None, model="m")
    assert "aucune clé envoyée" in message and "api_key_env" in message


def test_unknown_status_stays_short():
    assert explain_http_error(418, url="http://x", model="m") == "HTTP 418 depuis http://x"


@pytest.mark.parametrize(("status", "expected"), CASES)
def test_openai_compatible_explains(monkeypatch, status, expected):
    monkeypatch.setenv("PD_KEY", KEY)
    with FakeOpenAI(status=status) as server:
        executor = OpenAICompatible("mon-modele", base_url=server.base_url, api_key_env="PD_KEY")
        with pytest.raises(ExecutionError) as info:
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
        with pytest.raises(ExecutionError) as info:
            executor(view())
    message = str(info.value)
    assert message.startswith(f"HTTP {status} depuis {server.base_url} : ")
    assert expected in message
    assert KEY not in message and "body" not in message and "erreur serveur" not in message


def test_401_with_a_direct_key_does_not_talk_about_a_variable():
    """Clé passée en ``api_key`` (sans variable) : le message ne parle pas de « variable »."""
    message = explain_http_error(401, url="https://x/v1", model="m", key_env="api_key")
    assert "vérifiez la clé passée en api_key" in message and "variable api_key" not in message


def test_403_mentions_an_invalid_key():
    """Revalidation réelle (phase 4) : Scaleway répond 403, pas 401, à une clé invalide."""
    message = explain_http_error(403, url="https://x/v1", model="m", key_env="SCW_SECRET_KEY")
    assert "vérifiez la variable SCW_SECRET_KEY : clé invalide" in message
    assert "sans droits sur le modèle 'm'" in message
