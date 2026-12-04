"""0.6.0, round 3b (SecOps poc ``test_r3_cycle``): a cyclic output no longer crashes the run.

The guard and the task view read cycles since round 3b, but the audit fingerprint of an
executor's output did not: ``canonical`` recursed until ``RecursionError``, which escaped
``Orchestrator.run``. A cyclic (or too deeply nested) value now has no canonical form
(``TypeError``, like any other value without one): the audit reports it as
``output_unhashable`` and the run goes on, the guard deciding what goes out.
"""

from __future__ import annotations

import pytest

from petri_decide import MemoryAuditSink, Orchestrator
from petri_decide.audit import stable_hash
from test_fail_closed_and_egress_text import _config

EMAIL = "jean.dupont@exemple.fr"


def _cyclic(**items):
    value = dict(items)
    value["self"] = value
    return value


@pytest.mark.parametrize("kind", ["dict", "list", "nested"])
def test_a_cyclic_value_has_no_canonical_form(kind):
    if kind == "dict":
        value = _cyclic(offre="B")
    elif kind == "list":
        value = ["B"]
        value.append(value)
    else:
        value = {"a": [{"b": None}]}
        value["a"][0]["b"] = value
    with pytest.raises(TypeError, match="cycl"):
        stable_hash(value)


def test_a_too_deep_value_has_no_canonical_form():
    value: list = []
    for _ in range(5000):
        value = [value]
    with pytest.raises(TypeError, match="deep"):
        stable_hash(value)


def test_a_shared_reference_is_not_a_cycle():
    shared = {"offre": "B"}
    assert stable_hash({"a": shared, "b": [shared, shared]}) == stable_hash(
        {"a": {"offre": "B"}, "b": [{"offre": "B"}, {"offre": "B"}]}
    )


def _run(output):
    sent: list = []
    sink = MemoryAuditSink()

    def lookup(task):
        return output

    lookup.sends_to_llm = False

    def llm(task):
        sent.append(task)
        return "ok"

    orch = Orchestrator(
        _config(), executors={"crm": lookup, "llm": llm}, audit=sink, audit_key_env=None
    )
    return sent, sink, orch.run("Compare les offres A et B")


def test_a_cyclic_output_is_reported_unhashable_and_the_run_completes():
    sent, sink, result = _run(_cyclic(offre="B"))
    fired = next(e for e in sink.events if e.kind == "fired" and e.transition == "lookup")
    assert fired.output_hash is None
    assert fired.extra["output_unhashable"] == "dict"
    assert len(sent) == 1 and "run_llm" in result.path


def test_a_cyclic_output_with_personal_data_is_blocked_not_crashed():
    sent, _, result = _run(_cyclic(mail=EMAIL))
    assert sent == [] and "llm_failed" in result.path
    assert any("EgressBlocked" in error for error in result.errors)
