"""TP-11: ``token-pii`` is documented: README (en, fr), routing page with the measured
comparison and the recommendation, SECURITY limits, CHANGELOG, gliner2 revision note."""

from __future__ import annotations

from pathlib import Path

import petri_decide

ROOT = Path(__file__).resolve().parents[1]


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_readmes_point_to_the_detector():
    for name in ("README.md", "README.fr.md"):
        assert "token-pii" in read(
            name
        ) and "routing.md#the-built-in-token-pii-detector-070" in read(name)


def test_routing_page_has_options_table_comparison_and_recommendation():
    page = read("docs/routing.md")
    section = page[page.index("### The built-in `token-pii` detector (0.7.0)") :]
    section = section[: section.index("\n## ")]
    for option in (
        "model",
        "revision",
        "backend",
        "sha256",
        "threshold",
        "min_person_words",
        "flag",
        "labels",
    ):
        assert f"| `{option}`" in section, option
    for number in (
        "310 (86.1 %)",
        "312 (86.7 %)",
        "282 (78.3 %)",
        "307 (85.3 %)",
        "0ed0242d67a30ca6a83e5f118506ff1e1daf83ca",
    ):
        assert number in section, number
    assert "**Recommendation**" in section
    assert 'pip install "petri-decide[token-pii]"' in section


def test_security_lists_the_limits():
    section = read("SECURITY.md")
    section = section[section.index("**`token-pii`**") : section.index("- **Recommendation**")]
    for word in (
        "obfuscation",
        "first names alone",
        "public figures",
        "revalidate",
        "multilingual",
    ):
        assert word in section, word


def test_changelog_and_version():
    changelog = read("CHANGELOG.md")
    entry = changelog[changelog.index("## 0.7.0.dev0") : changelog.index("## 0.6.0")]
    for word in (
        "token-pii",
        "Egress guard by name only",
        "GLiNER v1",
        "processor.py:52",
        "not published",
    ):
        assert word in entry, word
    assert petri_decide.__version__ == "0.7.0.dev0"


def test_gliner2_revision_note_in_the_supply_chain_section():
    page = read("docs/routing.md")
    section = page[page.index("### Supply chain: pinning models and exports") :]
    assert "processor.py:52" in section[: section.index("\n## ")]
