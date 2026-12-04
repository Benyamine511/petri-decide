"""Second round of 0.6.0 (Tests T2-1, T2-2): safety properties that no test locked.

* T2-1: on a malformed input, a detector that raises (or returns something else than
  ``False``) raises its flag (fail-closed); the mutant that turns it fail-open survived.
* T2-2: the content the egress guard checks (``default_outgoing_text`` /
  ``outgoing_text``: text, summary of the previous failures, data of custom code) was
  never built by a test.
"""

from __future__ import annotations

import pytest

from petri_decide import ExecutionError, Orchestrator
from petri_decide.execution.egress import (
    EgressGuard,
    default_outgoing_text,
    outgoing_text,
    serialize_data,
)
from petri_decide.execution.task import Task
from petri_decide.routing import DecisionGate, DecisionPoint, LabelSpec

EMAIL = "jean.dupont@exemple.fr"
BIDI = "Bonjour \u202e tout le monde"  # bidi override: malformed input


class Fixed:
    def probabilities(self, text, labels, instruction):
        return {"cloud": 0.9, "local": 0.1}


def _gate(detector, error="err"):
    point = DecisionPoint(
        name="p",
        source="s",
        labels=(LabelSpec("cloud", "t_cloud"), LabelSpec("local", "t_local")),
        fallback="fb",
        error=error,
        detectors=("probe",),
    )
    return DecisionGate(point, Fixed(), {"probe": detector})


# -- T2-1 ------------------------------------------------------------------------------


def test_detector_raising_on_a_malformed_input_raises_its_flag():
    def broken(text):
        raise RuntimeError("detector down")

    decision = _gate(broken).decide(BIDI)
    assert decision.transition == "err"
    assert decision.flags == ("probe",)


@pytest.mark.parametrize("returned", [None, 0, "", "yes"])
def test_detector_returning_a_non_false_value_on_a_malformed_input_raises_its_flag(returned):
    decision = _gate(lambda text: returned).decide(BIDI)
    assert decision.flags == ("probe",)


def test_detector_returning_false_on_a_malformed_input_raises_nothing():
    seen = []

    def clean(text):
        seen.append(text)
        return False

    decision = _gate(clean).decide(BIDI)
    assert decision.flags == () and seen == [BIDI]  # called with the text itself


def test_failing_detector_is_also_fail_closed_in_the_egress_guard():
    def broken(text):
        raise RuntimeError("detector down")

    guard = EgressGuard({"probe": broken, "never": lambda t: False})
    assert guard("anything") == ("probe",)


# -- T2-2 ------------------------------------------------------------------------------


def _view(text="Compare A et B", data=None, errors=()):
    task = Task(run_id="r", text=text, data=dict(data or {}), errors=list(errors))
    view, _ = task.view("run_llm", 1)
    return view


def test_default_outgoing_text_is_the_text_alone_without_failures():
    assert default_outgoing_text(_view()) == "Compare A et B"


def test_default_outgoing_text_appends_the_failure_summary():
    sent = default_outgoing_text(_view(errors=[f"lookup: ExecutionError: no client {EMAIL}"]))
    assert sent.startswith("Compare A et B\n\nPrevious failed attempts:\n")
    assert EMAIL in sent  # the summary keeps what the executor would really send


class _LLM:
    sends_to_llm = True

    def __call__(self, task):
        return "ok"


class _Custom:
    def __call__(self, task):
        return "ok"


class _Own:
    def outgoing_text(self, view):
        return "exactly this"

    def __call__(self, task):
        return "ok"


class _BadOwn:
    def outgoing_text(self, view):
        return None

    def __call__(self, task):
        return "ok"


def test_outgoing_text_of_a_builtin_llm_executor_includes_the_data_too():
    # Third round (SecOps R2-2): the data is checked whatever the executor declares.
    view = _view(data={"email": EMAIL})
    sent = outgoing_text(_LLM(), view)
    assert sent.startswith("Compare A et B\n\n") and EMAIL in sent


def test_outgoing_text_of_custom_code_includes_its_data():
    view = _view(data={"email": EMAIL})
    sent = outgoing_text(_Custom(), view)
    assert sent.startswith("Compare A et B\n\n") and EMAIL in sent


def test_outgoing_text_without_data_is_the_default_text():
    assert outgoing_text(_Custom(), _view()) == "Compare A et B"


def test_executor_outgoing_text_takes_precedence_and_a_bad_one_falls_back():
    view = _view(data={"email": EMAIL})
    # Round 3b (Tests R3): the exact content, not a prefix: the executor's own text,
    # then the data serialized in full, whatever the executor declares.
    assert outgoing_text(_Own(), view) == "exactly this\n\n" + serialize_data(
        {"data": {"email": EMAIL}}
    )
    assert EMAIL in outgoing_text(_BadOwn(), view)


def test_error_summary_carrying_personal_data_is_blocked_before_a_function():
    sent: list[str] = []

    def lookup(task):
        raise ExecutionError(f"no client {EMAIL}")

    lookup.sends_to_llm = False  # local code

    def analyze(task):  # a plain function: guarded since the second round (N1)
        sent.append(task.text)
        return "ok"

    config = _config()
    orch = Orchestrator(config, executors={"crm": lookup, "llm": analyze}, audit_key_env=None)
    result = orch.run("Compare les offres A et B")
    assert sent == []
    assert "llm_failed" in result.path


def _config(error=None):
    config = {
        "name": "feedback",
        "net": {
            "places": ["request", "enrich", "llm", "done"],
            "initial": {"request": 1},
            "terminal": ["done"],
            "max_fires": 10,
            "max_calls": 2,
            "transitions": {
                "route_llm": {"pre": {"request": 1}, "post": {"enrich": 1}},
                "route_human": {"pre": {"request": 1}, "post": {"done": 1}},
                "lookup": {
                    "pre": {"enrich": 1},
                    "post": {"llm": 1},
                    "executor": "crm",
                    "max_calls": 0,
                    "on_failure": "lookup_failed",
                },
                "lookup_failed": {"pre": {"enrich": 1}, "post": {"llm": 1}},
                "run_llm": {
                    "pre": {"llm": 1},
                    "post": {"done": 1},
                    "executor": "llm",
                    "max_calls": 1,
                    "on_failure": "llm_failed",
                },
                "llm_failed": {"pre": {"llm": 1}, "post": {"done": 1}},
            },
        },
        "routing": {
            "name": "tri",
            "source": "request",
            "fallback": "route_human",
            "tau": 0.5,
            "detectors": ["pii"],
            "labels": {"complexe": {"transition": "route_llm", "keywords": ["compar"]}},
        },
        "executors": {"crm": {"type": "echo"}, "llm": {"type": "echo"}},
    }
    if error:
        config["routing"]["error"] = error
    return config


def test_detector_raising_on_a_malformed_input_flags_it_and_the_egress_guard_blocks():
    sent: list[str] = []

    def lookup(task):
        return "found"

    lookup.sends_to_llm = False

    def analyze(task):
        sent.append(task.text)
        return "ok"

    def fragile_pii(text):
        if "\u202e" in text:
            raise ValueError("cannot parse this text")
        return False

    orch = Orchestrator(
        _config(error="route_llm"),
        executors={"crm": lookup, "llm": analyze},
        detectors={"pii": fragile_pii},
        audit_key_env=None,
    )
    result = orch.run(BIDI)
    assert result.decisions[0].transition == "route_llm"
    assert result.decisions[0].flags == ("pii",)
    assert sent == []  # fail-closed up to the egress
    assert "llm_failed" in result.path
