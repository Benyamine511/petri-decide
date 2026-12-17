"""MANIFEST.in lists everything the test suite reads, so ``pytest`` passes from the sdist.

0.8.0 shipped a sdist whose ``tests/`` could not run (~148 failures: no ``README.fr.md``,
no ``.github/``, no ``tests/data/*.json``). This test fails as soon as a file the suite
needs is not covered by a ``MANIFEST.in`` directive.
"""

from __future__ import annotations

import fnmatch
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "MANIFEST.in"

pytestmark = pytest.mark.skipif(
    not MANIFEST.is_file(), reason="MANIFEST.in is only read from a source tree or a sdist"
)

# Files that tests, docs or CI checks read from the repository root (not from src/).
CRITICAL_FILES = (
    "README.md",
    "README.fr.md",
    "CHANGELOG.md",
    "LICENSE",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "CODE_OF_CONDUCT.md",
    ".github/workflows/ci.yml",
    ".github/workflows/publish.yml",
    ".github/dependabot.yml",
    ".github/requirements-audit.txt",
    ".github/requirements-build.txt",
    "tests/data/characterization.json",
    "tests/data/secops_benign_051.json",
    "tests/conftest.py",
    "tests/token_pii_fakes.py",
    "docs/getting-started.md",
    "docs/migration-0.8.0.md",
    "docs/migration-0.9.0.md",
)


def _directives() -> list[tuple[str, list[str]]]:
    rows = []
    for raw in MANIFEST.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            command, *args = line.split()
            rows.append((command, args))
    return rows


def _covered(relative: str) -> bool:
    """True when a ``MANIFEST.in`` include/graft/recursive-include directive matches."""
    path = Path(relative)
    for command, args in _directives():
        if command == "include" and any(fnmatch.fnmatch(relative, pattern) for pattern in args):
            return True
        if command == "graft" and args and relative.startswith(args[0].rstrip("/") + "/"):
            return True
        if command == "recursive-include" and args:
            directory, patterns = args[0], args[1:]
            if path.parts[: len(Path(directory).parts)] == Path(directory).parts and any(
                fnmatch.fnmatch(path.name, pattern) for pattern in patterns
            ):
                return True
    return False


@pytest.mark.parametrize("relative", CRITICAL_FILES)
def test_critical_file_is_in_the_manifest(relative):
    assert (ROOT / relative).is_file(), f"{relative} is expected in the repository"
    assert _covered(relative), f"{relative} is read by the suite but not in MANIFEST.in"


def test_every_data_file_of_tests_is_in_the_manifest():
    ignored = {"__pycache__", ".hypothesis", ".pytest_cache"}
    missing = [
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "tests").rglob("*")
        if path.is_file()
        and not ignored.intersection(path.relative_to(ROOT).parts)
        and path.suffix != ".pyc"
        and not _covered(path.relative_to(ROOT).as_posix())
    ]
    assert not missing, f"tests/ files missing from MANIFEST.in: {missing}"


def test_every_workflow_and_ci_file_is_in_the_manifest():
    missing = [
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / ".github").rglob("*")
        if path.is_file() and not _covered(path.relative_to(ROOT).as_posix())
    ]
    assert not missing, f".github files missing from MANIFEST.in: {missing}"
