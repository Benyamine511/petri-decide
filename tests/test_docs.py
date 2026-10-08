"""Phase 4 (G) : la documentation tient ses promesses (hello world exact, liens valides)."""

from __future__ import annotations

import os
import re
import subprocess
import sys

import pytest

from helpers import ROOT

DOCS = sorted((ROOT / "docs").glob("*.md"))
PAGES = [ROOT / "README.md", ROOT / "CHANGELOG.md", ROOT / "examples" / "README.md", *DOCS]
LINK = re.compile(r"\]\(([^)\s]+)\)")


def _blocks(text, language):
    return re.findall(rf"```{language}\n(.*?)```", text, flags=re.S)


def test_required_guides_exist():
    names = {p.name for p in DOCS}
    assert {
        "getting-started.md",
        "production.md",
        "migration-0.4.md",
        "faq.md",
        "calibration.md",
    } <= names


def test_readme_is_short_and_starts_with_the_quick_start():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert len(text.splitlines()) <= 135
    assert text.index("## Hello world") < text.index("## What is guaranteed")


@pytest.mark.parametrize("page", ["README.md", "docs/getting-started.md"])
def test_hello_world_runs_and_prints_what_is_documented(page):
    text = (ROOT / page).read_text(encoding="utf-8")
    code = next(b for b in _blocks(text, "python") if "example_config" in b)
    expected = _blocks(text, "text")[0].strip()
    assert len([line for line in code.splitlines() if line.strip()]) <= 10
    env = {k: v for k, v in os.environ.items() if not k.endswith(("_KEY", "_TOKEN"))}
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == expected


@pytest.mark.parametrize("page", PAGES, ids=lambda p: str(p.relative_to(ROOT)))
def test_relative_links_point_to_existing_files(page):
    for target in LINK.findall(page.read_text(encoding="utf-8")):
        if target.startswith(("http://", "https://", "#", "mailto:")):
            continue
        path = (page.parent / target.split("#", 1)[0]).resolve()
        assert path.exists(), f"{page.name}: broken link {target}"
