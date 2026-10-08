"""Version cohérente entre pyproject, le paquet et le CHANGELOG (0.4.0, 0.4.1, puis 0.4.2)."""

from __future__ import annotations

import re
import tomllib

import petri_decide
from helpers import ROOT


def test_version_is_042_everywhere():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["version"] == petri_decide.__version__ == "0.4.2"


def test_changelog_top_entry_is_the_released_version():
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    headers = re.findall(r"^## (.+)$", text, flags=re.M)
    # 0.5.0 in preparation: its notes sit above the released version until the bump.
    if headers[0] == "0.5.0 — unreleased":
        headers = headers[1:]
    assert re.fullmatch(r"0\.4\.2 — \d{4}-\d{2}-\d{2}", headers[0])
    assert "non publiée" not in headers[0]
    # 0.4.1 puis 0.4.0 restent en dessous, datées, avec leurs notes.
    assert re.fullmatch(r"0\.4\.1 — \d{4}-\d{2}-\d{2}", headers[1])
    assert re.fullmatch(r"0\.4\.0 — \d{4}-\d{2}-\d{2}", headers[2])
    # 0.3.1 n'a jamais été publiée : ses notes sont fusionnées dans 0.4.0.
    assert not any(h.startswith("0.3.1") for h in headers)
    assert "ex-0.3.1, jamais publiée" in text
    assert headers[3] == "0.3.0"
