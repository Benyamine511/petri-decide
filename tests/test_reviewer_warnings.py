"""Phase 3, item 15: ``default`` reviewer that approves everything, silent abandonment.

In 0.3.0: without configuration, the ``default`` reviewer approved everything without the
slightest warning; and a run whose executor failed then gave up (``give_up``) ended
"deployed" without output, with nothing reporting it.
"""

from __future__ import annotations

from helpers import TEMPLATE, load_yaml
from petri_decide import MemoryAuditSink, MemoryCheckpointStore, Orchestrator
from petri_decide.human.policies import RejectAll
from test_cli import call

COMPLEX = "Compare les offres A et B et recommande la meilleure."


def _warnings(orch):
    return [w for w in orch.verify(smoke=False).warnings if "reviewer" in w]


def test_implicit_approve_all_is_warned():
    config = load_yaml(TEMPLATE)
    del config["humans"]
    warnings = _warnings(Orchestrator(config))
    assert len(warnings) == 1
    assert "'default'" in warnings[0] and "default policy" in warnings[0]


def test_explicit_approve_all_is_warned_too():
    warnings = _warnings(Orchestrator(TEMPLATE))  # humans.default: approve_all
    assert len(warnings) == 1 and "(approve_all)" in warnings[0]


def test_real_review_policy_has_no_warning():
    assert _warnings(Orchestrator(TEMPLATE, human=RejectAll())) == []


def test_cli_verify_shows_the_warning():
    code, out, _ = call("verify", TEMPLATE)
    assert code == 0 and "automatically approves" in out


def _failing(task):
    task.charge(1)
    raise RuntimeError("panne")


def test_give_up_after_failure_is_not_a_silent_success():
    sink = MemoryAuditSink()
    store = MemoryCheckpointStore()
    orch = Orchestrator(TEMPLATE, executors={"llm": _failing}, audit=sink, checkpoints=store)
    result = orch.run(COMPLEX, run_id="r1")
    # 0.7.0: giving up ends on failed, never on a success (net.success, proven).
    assert result.final_state == "failed" and result.output is None
    assert len(result.warnings) == 1 and "run_llm failed" in result.warnings[0]
    assert result.to_dict()["warnings"] == list(result.warnings)
    assert sink.events[-1].extra == {"last_execution_failed": "run_llm"}
    assert orch.resume("r1").warnings == result.warnings  # finished run read again


def test_success_after_a_failure_has_no_warning():
    attempts = []

    def flaky(task):
        task.charge(1)
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("panne passagère")
        return "ok"

    result = Orchestrator(TEMPLATE, executors={"llm": flaky}).run(COMPLEX)
    assert result.output == "ok" and result.warnings == ()
