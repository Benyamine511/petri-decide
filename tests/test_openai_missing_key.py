"""Phase 3, point 18 : OpenAICompatible et une variable de clé absente.

Avant 0.3.1, ``OpenAICompatible(api_key_env="X")`` avec ``X`` absente ou vide envoyait
la requête **sans** en-tête ``Authorization`` (et comptait l'appel) : le fournisseur
répondait « HTTP 401 » sans dire quoi corriger. ``PydanticAIExecutor`` levait déjà une
erreur claire (I6) ; les deux exécutants se comportent maintenant de la même façon.
"""

from __future__ import annotations

from typing import ClassVar

import pytest

from petri_decide import ExecutionError, OpenAICompatible, Task


def view(max_calls=1):
    return Task("r", "question").view("t", max_calls)[0]


class Recorder:
    def __init__(self):
        self.calls = 0

    def __call__(self, request, timeout):
        self.calls += 1
        raise AssertionError("aucune requête ne doit partir")


@pytest.mark.parametrize("value", [None, ""])
def test_missing_key_env_is_a_clear_error_without_request(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("PD_ABSENT_KEY", raising=False)
    else:
        monkeypatch.setenv("PD_ABSENT_KEY", value)
    opener = Recorder()
    executor = OpenAICompatible(
        "mon-modele",
        base_url="http://exemple.invalid/v1",
        api_key_env="PD_ABSENT_KEY",
        opener=opener,
    )
    task_view = view()
    with pytest.raises(ExecutionError) as info:
        executor(task_view)
    message = str(info.value)
    assert "PD_ABSENT_KEY" in message and "absente ou vide" in message
    assert "aucune requête envoyée" in message and "'mon-modele'" in message
    assert opener.calls == 0
    assert task_view.calls_used == 0  # rien n'est parti : aucun appel compté


def test_same_message_as_pydantic_ai():
    from petri_decide.execution.secrets import missing_key_error

    assert str(missing_key_error("K", "m")) == (
        "variable d'environnement K absente ou vide : définissez-la avec la clé d'API "
        "du modèle 'm' (aucune requête envoyée)"
    )


def test_without_api_key_env_a_local_server_still_needs_no_key():
    seen = []

    class Response:
        headers: ClassVar[dict[str, str]] = {}

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, n=-1):
            if seen and seen[-1] == "lu":
                return b""
            seen.append("lu")
            return b'{"choices": [{"message": {"content": "ok"}}]}'

    def opener(request, timeout):
        seen.append(request.get_header("Authorization"))
        return Response()

    assert OpenAICompatible("m", opener=opener)(view()) == "ok"
    assert seen[0] is None
