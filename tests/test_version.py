"""Consistent version between pyproject, the package and the CHANGELOG (0.4.x, 0.5.0, 0.6.0)."""

from __future__ import annotations

import re
import tomllib

import petri_decide
from helpers import ROOT


def test_version_is_090_everywhere():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["dynamic"] == ["version"]  # read from _version.py
    assert petri_decide.__version__ == "0.9.0"
    migration = (ROOT / "docs" / "migration-0.5.md").read_text(encoding="utf-8")
    assert migration.splitlines()[0].startswith("# Migrating to 0.5 (from 0.4.2 to 0.5.0")
    guide = ROOT / "docs" / "migration-0.6.0.md"
    assert guide.exists()
    assert (
        guide.read_text(encoding="utf-8")
        .splitlines()[0]
        .startswith("# Migrating to 0.6.0 (from 0.5.0")
    )


def test_changelog_top_entry_is_the_released_version():
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    headers = re.findall(r"^## (.+)$", text, flags=re.M)
    assert headers[0] == "0.9.0 — 2026-12-17"
    assert re.fullmatch(r"0\.8\.1 — \d{4}-\d{2}-\d{2}", headers[1])
    assert re.fullmatch(r"0\.8\.0 — \d{4}-\d{2}-\d{2}", headers[2])
    assert "unreleased" not in headers[0]
    headers = headers[3:]
    assert re.fullmatch(r"0\.7\.1 — \d{4}-\d{2}-\d{2}", headers[0])
    assert re.fullmatch(r"0\.7\.0 — \d{4}-\d{2}-\d{2}", headers[1])
    assert re.fullmatch(r"0\.6\.1 — \d{4}-\d{2}-\d{2}", headers[2])
    assert re.fullmatch(r"0\.6\.0 — \d{4}-\d{2}-\d{2}", headers[3])
    assert re.fullmatch(r"0\.5\.0 — \d{4}-\d{2}-\d{2}", headers[4])
    assert "unreleased" not in headers[0]
    headers = headers[5:]
    assert re.fullmatch(r"0\.4\.2 — \d{4}-\d{2}-\d{2}", headers[0])
    # 0.4.1 then 0.4.0 stay below, dated, with their notes.
    assert re.fullmatch(r"0\.4\.1 — \d{4}-\d{2}-\d{2}", headers[1])
    assert re.fullmatch(r"0\.4\.0 — \d{4}-\d{2}-\d{2}", headers[2])
    # 0.3.1 was never published: its notes are merged into 0.4.0.
    assert not any(h.startswith("0.3.1") for h in headers)
    assert "ex-0.3.1, jamais publiée" in text
    assert headers[3] == "0.3.0"
