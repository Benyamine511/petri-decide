"""0.6.0, round 3c (SecOps, RevueCode): the published documentation states what the code does.

* The example of a mobile without its 0, ``6 12 34 56 78``, is an arithmetic progression
  (constant step 22), which the rule excludes as a list: it was not flagged. The example
  is replaced by one the detector flags, checked here, and the exclusion is a limit.
* Limits added to SECURITY.md: the SSH/SCP cue is a technical word anywhere earlier on
  the line; ``canonical`` refuses nesting deeper than 200 levels; a mobile stored as a
  ``Decimal`` is written as text and not read as a phone.
"""

from __future__ import annotations

import decimal
from pathlib import Path

import pytest

from petri_decide.execution.egress import EgressGuard
from petri_decide.execution.task import Task
from petri_decide.routing.detectors import detect_pii

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = "6 47 20 93 18"
DOCS = ("SECURITY.md", "CHANGELOG.md", "docs/migration-0.6.0.md", "docs/routing.md")


def _read(name):
    return " ".join((ROOT / name).read_text(encoding="utf-8").split())


@pytest.mark.parametrize("name", DOCS)
def test_the_mobile_without_its_zero_example_is_one_the_detector_flags(name):
    text = _read(name)
    assert "`6 12 34 56 78`" not in text
    assert f"`{EXAMPLE}`" in text


def test_the_documented_examples_behave_as_documented():
    assert detect_pii(EXAMPLE)
    assert not detect_pii("6 12 34 56 78")  # constant step: read as a list


def test_security_states_the_round_3c_limits():
    text = _read("SECURITY.md")
    assert "arithmetic progression" in text and "`6 12 34 56 78`" not in text
    assert "a technical word anywhere earlier on the same line" in text
    assert "`git : écris à jean@exemple.fr:/contact`" in text
    assert "nested deeper than 200 levels" in text
    assert "stored as a `Decimal`" in text


def test_the_limits_are_the_behaviour():
    assert not detect_pii("git : écris à jean@exemple.fr:/contact")
    assert not detect_pii("rsync puis écris à jean@exemple.fr:/contact")
    task = Task(run_id="r", text="Compare A et B", data={"n": decimal.Decimal("612345678")})
    view, _ = task.view("run_llm", 1)
    from petri_decide.execution.egress import outgoing_text

    assert EgressGuard({"pii": detect_pii})(outgoing_text(object(), view)) == ()
