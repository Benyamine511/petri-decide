"""Third round of 0.5.1 (RevueCode RC2-1, RC2-2): everything that can leave is checked.

The output of a local executor (``task.output``, ``task.outputs``) reached the next LLM
executor unchecked. The guard now checks the text, the failure summary, ``data``,
``output`` and ``outputs``, whatever the executor declares, value by value.
"""

from __future__ import annotations

import copy
import json

import pytest

from petri_decide import Orchestrator
from petri_decide.execution.egress import outgoing_text
from test_egress_guard import Capture, llm
from test_fail_closed_and_egress_text import _config, _view

PHONE = "07 98 76 54 32"


def _function(sent):
    def analyze(task):
        sent.append(json.dumps([task.text, task.output, dict(task.outputs)], default=str))
        return "ok"

    return analyze


def _lookup(output):
    def lookup(task):
        return output

    lookup.sends_to_llm = False  # local code: may read personal data
    return lookup


@pytest.mark.parametrize(
    "output",
    [
        f"client trouvé, rappeler au {PHONE}",
        {"client": {"tel": PHONE}},
        ["ok", {"contact": "c.martin@domaine-test.org"}],
    ],
)
def test_output_of_a_local_executor_is_checked_before_a_function(output):
    sent: list[str] = []
    executors = {"crm": _lookup(output), "llm": _function(sent)}
    orch = Orchestrator(_config(), executors=executors, audit_key_env=None)
    result = orch.run("Compare les offres A et B")
    assert sent == [] and "llm_failed" in result.path


def test_output_of_a_local_executor_is_checked_before_a_builtin_llm_executor():
    capture = Capture()
    executors = {"crm": _lookup(f"tel {PHONE}"), "llm": llm(capture)}
    orch = Orchestrator(copy.deepcopy(_config()), executors=executors, audit_key_env=None)
    result = orch.run("Compare les offres A et B")
    assert capture.bodies == [] and "llm_failed" in result.path


def test_clean_output_still_goes_out():
    sent: list[str] = []
    executors = {"crm": _lookup({"offre": "B", "prix": 12.5}), "llm": _function(sent)}
    orch = Orchestrator(_config(), executors=executors, audit_key_env=None)
    result = orch.run("Compare les offres A et B")
    assert len(sent) == 1 and "llm_failed" not in result.path


class _Own:
    def outgoing_text(self, view):
        return "only this"


def test_outgoing_text_covers_output_outputs_and_errors_whatever_the_executor_says():
    from petri_decide.execution.task import Task

    task = Task(run_id="r", text="t", errors=[f"lookup: ExecutionError: {PHONE}"])
    task.output = {"a": 1}
    task.outputs["lookup"] = {"mail": "c.martin@domaine-test.org"}
    view, _ = task.view("run_llm", 1)
    sent = outgoing_text(_Own(), view)
    assert sent.startswith("only this")
    assert PHONE in sent and "c.martin@domaine-test.org" in sent


def test_numbers_in_data_are_checked_as_text():
    # A card number stored as an int, a line break inside a string (escaped by JSON).
    view = _view(data={"carte": 4970101234567802, "rib": "BE71 0961\n2345 6769"})
    sent = outgoing_text(_Own(), view)
    assert "4970101234567802" in sent and "BE71 0961\n2345 6769" in sent
