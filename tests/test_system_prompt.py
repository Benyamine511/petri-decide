"""Phase 3, item 18: the user's system prompt and the JSON instruction are separate.

In 0.3.0, ``system += ("\\n\\nRéponds…").lstrip()`` removed the line breaks: the model
received "Sois bref.Réponds uniquement par un objet JSON…" (the JSON instruction was
French until 0.4; it is English since 0.5.0).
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
    assert content.startswith("Sois bref.\n\nAnswer only with a valid JSON object")
    assert "bref.Answer" not in content


def test_trailing_newlines_are_not_doubled():
    content = system_of(OpenAICompatible("m", system="Sois bref.\n\n", output_model=Sortie))
    assert content.startswith("Sois bref.\n\nAnswer")


def test_json_instruction_alone_and_system_alone_unchanged():
    assert system_of(OpenAICompatible("m", output_model=Sortie)).startswith("Answer only")
    assert system_of(OpenAICompatible("m", system="Sois bref.")) == "Sois bref."
    assert system_of(OpenAICompatible("m")) is None
