"""Internal design notes stay out of the source distribution; wording stays neutral.

``docs/production/`` (reconnaissance, threat model, roadmap, format notes) and
``docs/adr/`` are working documents of the maintainers: they are pruned from the sdist.
Security findings are referred to by neutral descriptions, with details kept for the
private channel of SECURITY.md.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "MANIFEST.in"
INTERNAL = ("docs/production", "docs/adr")
# Internal finding numbers of the hardening work (not the public CHANGELOG ones).
FINDING = re.compile(r"\bfinding \*{0,2}B1\b|\(B1\)|, B1\)|B1 fix|B1 reproduction|B1[- ]residual")


@pytest.mark.skipif(not MANIFEST.is_file(), reason="MANIFEST.in is read from a source tree")
@pytest.mark.parametrize("directory", INTERNAL)
def test_internal_design_documents_are_pruned_from_the_sdist(directory):
    lines = [line.split() for line in MANIFEST.read_text(encoding="utf-8").splitlines()]
    assert ["prune", directory] in lines


def _internal_texts() -> list[Path]:
    paths = [ROOT / "src" / "petri_decide" / "_run" / "checkpoints.py"]
    for directory in INTERNAL:
        paths += sorted((ROOT / directory).glob("*.md"))
    this = Path(__file__).resolve()
    paths += [path for path in sorted((ROOT / "tests").glob("*.py")) if path != this]
    return [path for path in paths if path.is_file()]


def test_internal_finding_numbers_are_not_used():
    found = [
        f"{path.relative_to(ROOT)}:{number}"
        for path in _internal_texts()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if FINDING.search(line)
    ]
    assert found == []
