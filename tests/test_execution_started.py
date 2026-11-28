"""Phase 3, item 9: the start of an execution is recorded BEFORE the executor is called.

In 0.3.0, the executor ran before any trace of its firing: if the audit failed on
``fired``, the side effect (a transfer...) had happened without any trace (r15), contrary
to "no processing takes place without a trace" (governance.md).
"""

from __future__ import annotations

import pytest

from helpers import TEMPLATE, fan_config, load_yaml
from petri_decide import (
    FileCheckpointStore,
    JsonlAuditSink,
    MemoryAuditSink,
    Orchestrator,
    verify_audit,
)

SIMPLE = "Résume ce paragraphe."
COMPLEX = "Compare les offres A et B et recommande la meilleure."


class FailingSink(MemoryAuditSink):
    def __init__(self, kind, transition):
        super().__init__()
        self.kind, self.transition = kind, transition

    def emit(self, event):
        if event.kind == self.kind and event.transition == self.transition:
            raise OSError("audit indisponible")
        super().emit(event)


def test_executor_is_not_called_if_its_start_cannot_be_traced():
    effects = []
    sink = FailingSink("execution_started", "run_simple")
    orch = Orchestrator(
        TEMPLATE, executors={"agent": lambda t: effects.append(1) or "ok"}, audit=sink
    )
    with pytest.raises(OSError, match="audit indisponible"):
        orch.run(SIMPLE)
    assert effects == []


def test_start_is_traced_before_the_side_effect():
    effects = []
    sink = FailingSink("fired", "run_simple")

    def agent(task):
        effects.append([(e.kind, e.transition) for e in sink.events][-1])
        return "ok"

    with pytest.raises(OSError, match="audit indisponible"):
        Orchestrator(TEMPLATE, executors={"agent": agent}, audit=sink).run(SIMPLE)
    assert effects == [("execution_started", "run_simple")]


def test_every_call_is_framed_by_start_and_end_events():
    def llm(task):
        task.charge(1)
        return "ok"

    sink = MemoryAuditSink()
    Orchestrator(TEMPLATE, executors={"llm": llm}, audit=sink).run(COMPLEX)
    trace = [(e.kind, e.transition) for e in sink.events]
    assert trace.index(("execution_started", "run_llm")) < trace.index(("fired", "run_llm"))
    assert trace.index(("execution_started", "approve")) < trace.index(("human_review", "approve"))
    started = {e.transition: e.extra for e in sink.events if e.kind == "execution_started"}
    assert started["run_llm"] == {"kind": "execute", "budget": 1}
    assert started["approve"] == {"kind": "approve", "reviewer": "default"}
    assert [e.seq for e in sink.events] == list(range(1, len(trace) + 1))


def test_parallel_batch_traces_all_starts_before_running():
    sink = MemoryAuditSink()
    order = []

    def executor(name):
        def run(task):
            order.append([e.kind for e in sink.events].count("execution_started"))
            return name

        return run

    Orchestrator(
        fan_config(), executors={"ea": executor("a"), "eb": executor("b")}, audit=sink
    ).run("x")
    assert order == [2, 2]


def test_executor_skipped_for_exhausted_budget_has_no_start_event():
    config = load_yaml(TEMPLATE)
    config["net"]["max_calls"] = 1

    def failing(task):
        task.charge(1)
        raise RuntimeError("panne")

    sink = MemoryAuditSink()
    Orchestrator(config, executors={"llm": failing}, audit=sink, require_verified=False).run(
        COMPLEX
    )
    starts = [e for e in sink.events if e.kind == "execution_started" and e.transition == "run_llm"]
    failures = [e for e in sink.events if e.kind == "execution_failed"]
    assert len(starts) == 1 and len(failures) == 2


def test_chain_and_seq_stay_valid_across_a_resume(tmp_path):
    class Crash(BaseException):
        pass

    def crash(task):
        raise Crash()

    def ok(task):
        task.charge(1)
        return "ok"

    path = tmp_path / "audit.jsonl"
    store = FileCheckpointStore(tmp_path / "ck")
    with (
        Orchestrator(
            TEMPLATE, executors={"llm": crash}, checkpoints=store, audit=JsonlAuditSink(path)
        ) as orch,
        pytest.raises(Crash),
    ):
        orch.run(COMPLEX, run_id="r1")
    with Orchestrator(
        TEMPLATE, executors={"llm": ok}, checkpoints=store, audit=JsonlAuditSink(path)
    ) as orch:
        orch.resume("r1")
    report = verify_audit(path)
    assert report.ok, report.summary()
