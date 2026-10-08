"""No placeholder is left in the distributed files; contact and URLs are the real ones."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from helpers import CONTACT_EMAIL, REPO_URL, ROOT

# Built from parts so that this file does not match its own patterns.
_PLACEHOLDER = re.compile(
    "__" + r"(?:[A-Z][A-Z0-9]*_)*(?:EMAIL|URL|CONTACT|NAME|AUTHOR|TODO)" + "__"
)
_OLD_URL = "github.com/" + "benyamine/"
_SKIPPED_DIRS = {".git", ".venv", "venv", "build", "dist", "node_modules", "__pycache__"}
_TEXT_SUFFIXES = {".md", ".py", ".toml", ".yaml", ".yml", ".txt", ".cfg", ".in", ".jsonl", ".json"}


def _text_files() -> list[Path]:
    files = []
    for path in ROOT.rglob("*"):
        parts = set(path.relative_to(ROOT).parts)
        if parts & _SKIPPED_DIRS or any(p.startswith(".") and p != ".github" for p in parts):
            continue
        if path.is_file() and (path.suffix in _TEXT_SUFFIXES or path.name == "LICENSE"):
            files.append(path)
    return files


def test_the_scan_covers_the_project_files():
    names = {p.relative_to(ROOT).as_posix() for p in _text_files()}
    for expected in ("README.md", "SECURITY.md", "pyproject.toml", ".github/workflows/ci.yml"):
        assert expected in names


def test_no_placeholder_or_old_url_remains():
    found = []
    for path in _text_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), 1):
            if _PLACEHOLDER.search(line) or _OLD_URL in line:
                found.append(f"{path.relative_to(ROOT).as_posix()}:{number}: {line.strip()}")
    assert not found, "\n".join(found)


def test_security_and_code_of_conduct_give_the_contact_address():
    for name in ("SECURITY.md", "CODE_OF_CONDUCT.md"):
        assert f"mailto:{CONTACT_EMAIL}" in (ROOT / name).read_text(encoding="utf-8"), name


def test_package_metadata_names_the_maintainer_and_the_repository():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    for field in ("authors", "maintainers"):
        assert {"name": "Benyamine Mazouni", "email": CONTACT_EMAIL} in project[field]
    urls = project["urls"]
    assert urls["Repository"] == urls["Homepage"] == REPO_URL
    assert all(url.startswith(REPO_URL) for url in urls.values()), urls
