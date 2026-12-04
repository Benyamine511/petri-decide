"""0.6.0, round 3b (SecOps poc ``test_r3_outputs``, R3-C): a mobile number stored as a number.

A French mobile number kept as an ``int`` or a ``float`` loses its leading 0
(``612345678``, ``612345678.0``) or its ``+`` (``33612345678``). Written in text, such a
bare number is not flagged (it is also an order or account number: no false positive in
text). In structured content (``data``, ``output``, ``outputs``), a number of exactly
nine digits starting with 6 or 7, or of eleven digits starting with 336 or 337, is also
checked as the phone number it can be (fail-closed); other numbers are not.
"""

from __future__ import annotations

import pytest

from petri_decide.execution.egress import EgressGuard, serialize_data
from petri_decide.execution.task import Task
from petri_decide.routing.detectors import detect_pii
from test_egress_opaque_objects import _run, egress_flags

GUARD = EgressGuard({"pii": detect_pii})


def _view(data=None, output=None):
    task = Task(run_id="r", text="Compare A et B", data=dict(data or {}))
    task.output = output
    view, _ = task.view("run_llm", 1)
    return view


@pytest.mark.parametrize(
    "value",
    [612345678, 712345678, 612345678.0, 33612345678, 33712345678.0, [612345678]],
    ids=["int-6", "int-7", "float", "int-33", "float-33", "in-a-list"],
)
@pytest.mark.parametrize("where", ["data", "output"])
def test_a_mobile_number_stored_as_a_number_is_flagged(value, where):
    view = _view(data={"n": value}) if where == "data" else _view(output=value)
    assert egress_flags(GUARD, object(), view) == ("pii",)


def test_it_is_blocked_end_to_end():
    sent, result = _run({"n": 761428539})
    assert sent == [] and "llm_failed" in result.path


@pytest.mark.parametrize(
    "value",
    [123456789, 512345678, 61234567, 6123456789, 612345678.5, 34612345678, True, -612345678],
    ids=[
        "9-digits-1",
        "9-digits-5",
        "8-digits",
        "10-digits",
        "fraction",
        "int-34",
        "bool",
        "negative",
    ],
)
def test_other_numbers_are_not_flagged(value):
    assert egress_flags(GUARD, object(), _view(data={"n": value})) == ()


def test_the_same_digits_in_text_are_not_flagged():
    assert not detect_pii("Commande 761428539 expédiée")
    assert egress_flags(GUARD, object(), _view(data={"n": "761428539"})) == ()


def test_the_written_value_is_unchanged():
    assert '"n": 612345678' in serialize_data({"n": 612345678})
