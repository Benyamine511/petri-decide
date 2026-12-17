"""Branches of the effect lifecycle and receipt stores named by the review of point 6.

Synthetic data only; deterministic (events and a held lock, no timing assumptions).
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from helpers import crash_after_effect_send, fan_config
from petri_decide import (
    CheckpointError,
    EffectReviewRequired,
    EffectState,
    FileCheckpointStore,
    Idempotent,
    MemoryEffectStore,
    MemoryReceiptStore,
    Orchestrator,
    OutcomeUnknown,
    ReceiptError,
)
from petri_decide.effects.lifecycle import run_effect
from petri_decide.effects.stores import FileEffectStore
from petri_decide.execution.task import Task

S = EffectState

_HOLD_LOCK = (
    "import sys\n"
    "from petri_decide.persistence.store import _try_lock\n"
    "stream = open(sys.argv[1], 'a+')\n"
    "_try_lock(stream)\n"
    "print('locked', flush=True)\n"
    "sys.stdin.read()\n"
)


def _view(run_id: str = "run-1", transition: str = "pay") -> Any:
    view, _ = Task(run_id=run_id, text="synthetic").view(transition, 0)
    return view


def _encode(output: Any) -> Any:
    if isinstance(output, set):
        raise CheckpointError("synthetic: not JSON")
    return output


def test_a_result_that_cannot_be_stored_leaves_the_effect_unknown():
    store = MemoryEffectStore()
    sent: list[str] = []

    def send(task: Any) -> Any:
        sent.append(task.idempotency_key)
        return {"not", "json"}

    with pytest.raises(EffectReviewRequired, match="awaits a human decision"):
        for _ in range(2):
            run_effect(
                _view(),
                "run-1:pay:0",
                store=store,
                executor=send,
                reconciler=None,
                on_unknown="fail",
                clock=time.time,
                encode=_encode,
                decode=lambda value: value,
            )
    record = store.get("run-1:pay:0")
    assert (record.state, record.error) == (S.ESCALATED, "UnstorableOutput")
    assert sent == ["run-1:pay:0"]


class _PlainTask:
    """A task view without fenced(): an effect written outside any lease."""

    run_id = "run-1"
    transition = "pay"
    idempotency_key = "run-1:pay:0"


def test_an_effect_written_outside_a_lease_is_stored():
    store = MemoryEffectStore()
    output = run_effect(
        _PlainTask(),
        "run-1:pay:0",
        store=store,
        executor=lambda task: {"charged": 10},
        reconciler=None,
        on_unknown="fail",
        clock=time.time,
        encode=lambda value: value,
        decode=lambda value: value,
    )
    assert output == {"charged": 10}
    record = store.get("run-1:pay:0")
    assert (record.state, record.token) == (S.SUCCEEDED, None)
    assert store.was_begun("run-1", "run-1:pay:0")


def test_the_effect_store_lock_timeout_writes_nothing(tmp_path):
    store = FileEffectStore(tmp_path / "effects", lock_timeout=0.05)
    # Another process holds the folder lock until its stdin closes (no import of this
    # test module in the child, unlike a spawned function).
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLD_LOCK, str(tmp_path / "effects" / ".effects.lock")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline() == "locked\n"
        from petri_decide.effects import advance

        with pytest.raises(ReceiptError, match="lock stayed taken"):
            store.put(advance(None, S.IN_FLIGHT, key="run-1:pay:0", now=1.0))
        assert store.get("run-1:pay:0") is None
    finally:
        assert holder.stdin is not None
        holder.stdin.close()
        holder.wait(30)
        holder.stdout.close()
    from petri_decide.effects import advance

    store.put(advance(None, S.IN_FLIGHT, key="run-1:pay:0", now=1.0))
    assert store.get("run-1:pay:0").state is S.IN_FLIGHT


def test_the_begin_if_absent_loser_returns_the_finished_receipt():
    class WinnerFinished(MemoryReceiptStore):
        """Another caller recorded and completed the key after our read."""

        def begin_if_absent(self, key: str) -> bool:
            self.begin(key)
            self.complete(key, "done by the other caller")
            return False

    sent: list[int] = []

    def pay(task: Any) -> str:
        sent.append(1)
        return "ok"

    pay.sends_to_llm = False  # type: ignore[attr-defined]
    assert Idempotent(pay, WinnerFinished())(_view()) == "done by the other caller"
    assert sent == []


def test_the_begin_if_absent_loser_without_a_result_raises_outcome_unknown():
    class WinnerStillRunning(MemoryReceiptStore):
        def begin_if_absent(self, key: str) -> bool:
            self.begin(key)
            return False

    pay = lambda task: "ok"  # noqa: E731
    pay.sends_to_llm = False  # type: ignore[attr-defined]
    with pytest.raises(OutcomeUnknown, match="started concurrently"):
        Idempotent(pay, WinnerStillRunning())(_view())


class _Bank:
    sends_to_llm = False

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.barrier = threading.Barrier(2, timeout=30)

    def __call__(self, task: Any) -> Any:
        self.sent.append(task.idempotency_key)
        self.barrier.wait()
        raise TimeoutError("synthetic timeout")


def test_two_effects_paused_in_one_batch_are_reported_together():
    config = fan_config(parallel=True)
    store = MemoryEffectStore()
    shared = _Bank()
    banks = {"ea": shared, "eb": shared}
    orch = Orchestrator(
        config,
        executors={name: Idempotent(bank, store) for name, bank in banks.items()},
    )
    with pytest.raises(EffectReviewRequired, match="paused: effects") as caught:
        orch.run("synthetic request", run_id="fan-1")
    assert sorted(caught.value.keys) == ["fan-1:run_a:0", "fan-1:run_b:0"]
    assert sorted(shared.sent) == ["fan-1:run_a:0", "fan-1:run_b:0"]
    assert sorted(r.state for r in store.records()) == [S.ESCALATED, S.ESCALATED]


NET = {
    "net": {
        "places": ["start", "paid", "failed"],
        "initial": {"start": 1},
        "terminal": ["paid", "failed"],
        "transitions": {
            "pay": {
                "pre": {"start": 1},
                "post": {"paid": 1},
                "executor": "bank",
                "max_calls": 0,
                "on_failure": "give_up",
            },
            "give_up": {"pre": {"start": 1}, "post": {"failed": 1}},
        },
    }
}


def _resume(root):
    import test_effects_processes as processes

    bank = processes.Ledger(root, "")
    try:
        with Orchestrator(
            NET,
            executors={"bank": Idempotent(bank, FileEffectStore(Path(root) / "effects"))},
            checkpoints=FileCheckpointStore(Path(root) / "cp"),
        ) as orch:
            outcome = orch.resume("r1").final_state
    except Exception as exc:  # noqa: BLE001 (reported to the assertion)
        outcome = type(exc).__name__
    return outcome, processes._ledger(root)


def _crash(root):
    import multiprocessing

    process = multiprocessing.get_context("spawn").Process(
        target=crash_after_effect_send, args=(str(root), NET)
    )
    process.start()
    process.join(60)
    assert process.exitcode == 3


@pytest.mark.parametrize("damage", ["begun", "record"])
def test_an_unreadable_effect_store_stops_the_run_without_the_failure_branch(tmp_path, damage):
    _crash(tmp_path)
    store = FileEffectStore(tmp_path / "effects")
    if damage == "begun":
        store._path("r1:pay:0").unlink()
        next((tmp_path / "effects").glob("*.begun")).write_text("{bad", "utf-8")
    else:
        store._path("r1:pay:0").write_text("{bad", "utf-8")
    assert _resume(tmp_path) == ("ReceiptError", ["r1:pay:0"])
