"""Phase 3, point 18 : le prompt système de l'utilisateur et la consigne JSON sont séparés.

Avant 0.3.1, ``system += ("\\n\\nRéponds…").lstrip()`` retirait les sauts de ligne : le
modèle recevait « Sois bref.Réponds uniquement par un objet JSON… ».
"""

from __future__ import annotations

from pydantic import BaseModel

from petri_decide import OpenAICompatible, Task


class Sortie(BaseModel):
    reco: str


def system_of(executor):
    messages = executor._messages(Task("r", "q").view("t", 1)[0])
    return messages[0]["content"] if messages[0]["role"] == "system" else None


def test_user_system_and_json_instruction_are_separate_paragraphs():
    executor = OpenAICompatible("m", system="Sois bref.", output_model=Sortie)
    content = system_of(executor)
    assert content.startswith("Sois bref.\n\nRéponds uniquement par un objet JSON")
    assert "bref.Réponds" not in content


def test_trailing_newlines_are_not_doubled():
    content = system_of(OpenAICompatible("m", system="Sois bref.\n\n", output_model=Sortie))
    assert content.startswith("Sois bref.\n\nRéponds")


def test_json_instruction_alone_and_system_alone_unchanged():
    assert system_of(OpenAICompatible("m", output_model=Sortie)).startswith("Réponds uniquement")
    assert system_of(OpenAICompatible("m", system="Sois bref.")) == "Sois bref."
    assert system_of(OpenAICompatible("m")) is None
