"""Third round of 0.6.0 (SecOps R2-2): the egress guard no longer trusts the executor.

``task.data`` is always checked, serialized in full, whatever ``sends_to_llm`` and
``outgoing_text()`` say: an executor declaring ``sends_to_llm = True`` or an
``outgoing_text()`` that leaves the data out could send personal data held in ``data``.
"""

from __future__ import annotations

import dataclasses
import json

from petri_decide import Orchestrator
from petri_decide.execution.egress import outgoing_text
from test_fail_closed_and_egress_text import _config, _view

PHONE = "07 98 76 54 32"
MAIL = "c.martin+factures@domaine-test.org"


def _run(executor, data):
    sent: list[str] = []

    def lookup(task):
        return "found"

    lookup.sends_to_llm = False

    def wrapped(task):
        sent.append(task.text + "\n" + json.dumps(dict(task.data), default=str))
        return "ok"

    for name in ("sends_to_llm", "outgoing_text"):
        if hasattr(executor, name):
            setattr(wrapped, name, getattr(executor, name))
    orch = Orchestrator(_config(), executors={"crm": lookup, "llm": wrapped}, audit_key_env=None)
    result = orch.run("Compare les offres A et B", data=data)
    return sent, result.path


class _DeclaresLLM:
    sends_to_llm = True


class _Understates:
    @staticmethod
    def outgoing_text(view):
        return view.text  # the executor sends data too, but says it does not


def test_executor_declaring_sends_to_llm_true_has_its_data_checked():
    sent, path = _run(_DeclaresLLM(), {"tel": PHONE})
    assert sent == [] and "llm_failed" in path


def test_executor_whose_outgoing_text_leaves_the_data_out_has_its_data_checked():
    sent, path = _run(_Understates(), {"factures": MAIL})
    assert sent == [] and "llm_failed" in path


def test_outgoing_text_always_includes_the_data():
    view = _view(data={"client": {"contact": [MAIL]}})
    assert MAIL in outgoing_text(_DeclaresLLM(), view)
    assert MAIL in outgoing_text(_Understates(), view)


def test_nested_and_multiline_data_values_are_checked_as_written():
    # A JSON dump escapes the line break; the value is also checked as written.
    view = _view(data={"rib": {"lignes": ["FR76 3000 6000 01\n12 3456 7890 189"]}})
    sent = outgoing_text(_DeclaresLLM(), view)
    assert "FR76 3000 6000 01\n12 3456 7890 189" in sent


@dataclasses.dataclass
class _Client:
    name: str
    phone: str


def test_objects_in_data_are_serialized_with_their_fields():
    view = _view(data={"client": _Client("C. Martin", PHONE)})
    assert PHONE in outgoing_text(_DeclaresLLM(), view)


def test_clean_data_still_goes_out():
    sent, path = _run(_DeclaresLLM(), {"produit": "offre B", "quantite": 3})
    assert len(sent) == 1 and "llm_failed" not in path
