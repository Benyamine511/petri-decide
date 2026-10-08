"""I5 (d) : les garanties annoncées par le README sont exactes (avec leurs conditions)."""

from __future__ import annotations

import re

from helpers import ROOT


def _section(text: str, title: str) -> str:
    start = text.index(title)
    end = text.find("\n## ", start + len(title))
    return re.sub(r"\s+", " ", text[start : end if end != -1 else None])


def test_readme_guarantees_state_their_conditions():
    section = _section((ROOT / "README.md").read_text(encoding="utf-8"), "## Ce qui est garanti")
    # Formulations absolues de 0.3.0, inexactes.
    assert "chaque run finit dans un état final propre" not in section
    assert "quel que soit le comportement du routeur" not in section
    # Conditions et limites désormais explicites.
    for expected in (
        "MalformedInput",
        "on_failure",
        "fail-closed",
        "RunLockedError",
        "appels de modèle comptés",
        "task.record()",
        "au moins une fois",
        "expressions régulières",
        "audit-verify",
    ):
        assert expected in section.replace("**", ""), expected


def test_verification_doc_lists_what_is_not_proven():
    section = _section(
        (ROOT / "docs" / "verification.md").read_text(encoding="utf-8"),
        "## Ce qui n'est pas prouvé",
    )
    for expected in ("MalformedInput", "fail-closed", "task.charge()", "RunLockedError"):
        assert expected in section.replace("*", ""), expected
