"""I5 (d) : les garanties annoncées par le README sont exactes (avec leurs conditions)."""

from __future__ import annotations

import re

from helpers import ROOT


def _section(text: str, title: str) -> str:
    start = text.index(title)
    end = text.find("\n## ", start + len(title))
    return re.sub(r"\s+", " ", text[start : end if end != -1 else None])


def test_readme_guarantees_state_their_conditions():
    section = _section((ROOT / "README.md").read_text(encoding="utf-8"), "## What is guaranteed")
    # Formulations absolues de 0.3.0, inexactes.
    assert "every run ends in a clean final state" not in section
    assert "whatever the router does" not in section
    # Conditions et limites désormais explicites.
    for expected in (
        "MalformedInput",
        "on_failure",
        "fail-closed",
        "RunLockedError",
        "counted model calls",
        "task.record()",
        "at least once",
        "regular expressions",
        "audit-verify",
    ):
        assert expected in section.replace("**", ""), expected


def test_verification_doc_lists_what_is_not_proven():
    section = _section(
        (ROOT / "docs" / "verification.md").read_text(encoding="utf-8"),
        "## What is not proven",
    )
    for expected in ("MalformedInput", "fail-closed", "task.charge()", "RunLockedError"):
        assert expected in section.replace("*", ""), expected
