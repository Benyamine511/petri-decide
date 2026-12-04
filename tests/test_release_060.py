"""Release 0.6.0: the breaking changes and the remaining limits are written down.

Red on 0.5.0: no entry, no migration guide, SECURITY.md and docs/routing.md still
described the 0.5.0 pii detector (no normalization, "numbers written in words" missed).
The fixes were first prepared as 0.5.1; because of their breaking changes the user chose
0.6.0 (2026-12-04): 0.5.1 was never published and its notes are merged into 0.6.0.
"""

from __future__ import annotations

import re

import pytest

from helpers import ROOT

CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
MIGRATION = ROOT / "docs" / "migration-0.6.0.md"
SECURITY = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
ROUTING = (ROOT / "docs" / "routing.md").read_text(encoding="utf-8")


def _entry():
    start = CHANGELOG.index("## 0.6.0")
    return CHANGELOG[start : CHANGELOG.index("## 0.5.0")]


def _migration():
    return MIGRATION.read_text(encoding="utf-8") if MIGRATION.exists() else ""


# Every breaking change of 0.6.0, as identifiers that both documents must name.
BREAKING = [
    "conformal_redirected",
    "EgressBlocked",
    "conformal@2",
    "checkpoint@2",
    "unkeyed",
    "keep_finished_data",
    "allow_insecure_http",
    "transformers",
    "require_audit_key",
    "kw_only",
    "--observed-accuracy",
    "Reason",
    "close()",
    "RunError",
    "petri_decide._run",
    "key_id",
    "MalformedInput",
    # third round
    "`outputs`",
    "content_fingerprint",
    "content_hash",
]


def test_changelog_has_a_dated_060_entry_with_a_breaking_section():
    assert re.search(r"^## 0\.6\.0 — \d{4}-\d{2}-\d{2}$", CHANGELOG, flags=re.M)
    entry = _entry()
    assert "docs/migration-0.6.0.md" in entry
    assert "### Changed (breaking" in entry
    assert "### Security" in entry and "### Fixed" in entry


@pytest.mark.parametrize("word", BREAKING)
def test_each_breaking_change_is_in_the_changelog_and_the_migration_guide(word):
    assert "## 0.6.0" in CHANGELOG
    assert word in _entry()
    assert word in _migration()


def test_migration_guide_gives_a_restore_line_per_breaking_change():
    text = _migration()
    assert text.startswith("# Migrating to 0.6.0 (from 0.5.0")
    assert "| Change | Who is affected | Restore the 0.5.0 behavior |" in text
    rows = [line for line in text.splitlines() if line.startswith("| ") and "---" not in line]
    assert len(rows) >= 20


def test_security_policy_documents_the_semantic_limits_of_the_pii_detector():
    assert "## Semantic limits of the PII detectors" in SECURITY
    section = SECURITY[SECURITY.index("## Semantic limits of the PII detectors") :]
    for word in ("names", "0.6.0", "gliner-entities", "normaliz", "recall", "measured"):
        assert word in section, word
    assert "33" in section  # the audit variants, re-measured


def test_routing_doc_describes_the_060_detector():
    section = ROUTING[ROUTING.index("### The built-in `pii` detector") :]
    section = section[: section.index("\n### ", 10)]
    assert "normaliz" in section
    assert "nor numbers\nwritten in words" not in section
    assert "street address" in section


# 0.5.1 was never published: no document, source or workflow may still present it as a
# version, except the CHANGELOG sentence that says so.
_SCANNED = ("README.md", "README.fr.md", "SECURITY.md", "CONTRIBUTING.md", "pyproject.toml")
_TREES = ("docs", "src", "scripts", ".github", "examples")


def _files_mentioning_051():
    files = [ROOT / name for name in _SCANNED if (ROOT / name).exists()]
    for tree in _TREES:
        files += [
            p
            for p in (ROOT / tree).rglob("*")
            if p.is_file() and p.suffix != ".pyc" and ".egg-info" not in str(p)
        ]
    return sorted(
        str(p.relative_to(ROOT))
        for p in files
        if "0.5.1" in p.read_text(encoding="utf-8", errors="ignore")
    )


def test_no_document_still_presents_051_as_a_version():
    assert _files_mentioning_051() == []
    assert not (ROOT / "docs" / "migration-0.5.1.md").exists()


def test_changelog_says_051_was_never_published():
    assert "## 0.5.1" not in CHANGELOG
    mentions = [line for line in CHANGELOG.splitlines() if "0.5.1" in line]
    assert mentions and all("never published" in line for line in mentions), mentions
