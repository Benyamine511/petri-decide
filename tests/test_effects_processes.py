"""Crash matrix of an external effect across real processes (roadmap point 6, ADR 0004).

A child process runs a payment through an effect store and is killed (os._exit) at one
of the points listed by the brief: before the IN_FLIGHT record, after it but before the
send, after the send but before the result is stored, after the result but before the
checkpoint, after the checkpoint but before the final audit event, and during the
reconciliation. The synthetic remote side is a ledger file of the keys it received.
Whatever the crash point, the payment is never in the ledger twice, and an outcome
that cannot be known is never sent again blindly. Deterministic: no sleeping, the
takeover after the lease TTL is a clock shifted past it.
"""

from __future__ import annotations

import multiprocessing
import os
import time
from pathlib import Path

import pytest

from petri_decide import (
    EffectReviewRequired,
    EffectState,
    FileCheckpointStore,
    FileEffectStore,
    FileRunCoordinator,
    Idempotent,
    Orchestrator,
    Reconciliation,
    RunLockedError,
)
from petri_decide.audit.sinks import JsonlAuditSink

TTL = 60.0
TIMEOUT = 60
CRASH = 3
KEY = "synthetic-test-only-effect-crash-key-5e7a9c1e3b5d7f9a1c3e5b7d9f1a"
TEXT = "synthetic refund request 0001"
CONTEXT = multiprocessing.get_context("spawn")
NET = {
    "net": {
        "places": ["start", "paid"],
        "initial": {"start": 1},
        "terminal": ["paid"],
        "transitions": {
            "pay": {"pre": {"start": 1}, "post": {"paid": 1}, "executor": "bank", "max_calls": 0}
        },
    }
}


def _crash() -> None:
    os._exit(CRASH)


class Ledger:
    """Synthetic remote payment API: appends each key it receives (synced)."""

    sends_to_llm = False

    def __init__(self, root: str, mode: str) -> None:
        self.path, self.crash_mode = Path(root) / "ledger.txt", mode

    def __call__(self, task):
        if self.crash_mode == "before_send":
            _crash()
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(task.idempotency_key + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        if self.crash_mode == "after_send":
            _crash()
        return {"charged": 10}


class LedgerReconciler:
    """Asks the synthetic remote side whether a key was received."""

    def __init__(self, root: str, crash: bool = False) -> None:
        self.path, self.crash = Path(root) / "ledger.txt", crash

    def reconcile(self, record):
        if self.crash:
            _crash()
        if self.path.exists() and record.key in self.path.read_text("utf-8").split():
            return Reconciliation.succeeded({"charged": 10})
        return Reconciliation.not_executed()


class Effects(FileEffectStore):
    def __init__(self, directory: Path, mode: str) -> None:
        super().__init__(directory)
        self.crash_mode = mode

    def put(self, record):
        if self.crash_mode == "before_in_flight" and record.state is EffectState.IN_FLIGHT:
            _crash()
        super().put(record)


class Checkpoints(FileCheckpointStore):
    def __init__(self, directory: Path, mode: str) -> None:
        super().__init__(directory)
        self.crash_mode = mode

    def save(self, run_id, state):
        if self.crash_mode == "after_receipt" and "pay" in state.get("path", []):
            _crash()
        super().save(run_id, state)


class Audit(JsonlAuditSink):
    def __init__(self, path: Path, mode: str) -> None:
        super().__init__(path)
        self.crash_mode = mode

    def emit(self, event):
        if self.crash_mode == "before_final_event" and event.kind == "run_finished":
            _crash()
        super().emit(event)


def _orchestrator(root: str, mode: str = "", phase: int = 0, reconciler: str = "") -> Orchestrator:
    base = Path(root)
    found = None
    if reconciler:
        found = LedgerReconciler(root, crash=reconciler == "crashing")
    effect = Idempotent(Ledger(root, mode), Effects(base / "effects", mode), reconciler=found)
    return Orchestrator(
        NET,
        executors={"bank": effect},
        checkpoints=Checkpoints(base / "checkpoints", mode),
        coordinator=FileRunCoordinator(
            base / "leases", clock=lambda: time.time() + phase * (TTL + 1)
        ),
        lease_ttl=TTL,
        audit=[Audit(base / "audit.jsonl", mode)],
        audit_key=KEY,
        audit_key_env=None,
    )


def _outcome(call) -> str:
    try:
        return call().final_state
    except EffectReviewRequired:
        return "paused"
    except RunLockedError:
        return "locked"


def _child(root, mode, phase, reconciler, resume, barrier, results) -> None:
    with _orchestrator(root, mode, phase, reconciler) as orch:
        if barrier is not None:
            barrier.wait(TIMEOUT)
        if resume:
            results.put(_outcome(lambda: orch.resume("r1")))
        else:
            results.put(_outcome(lambda: orch.run(TEXT, run_id="r1")))


def _spawn(root, mode="", phase=0, reconciler="", *, resume=False, barrier=None, results=None):
    results = results if results is not None else CONTEXT.Queue()
    process = CONTEXT.Process(
        target=_child, args=(str(root), mode, phase, reconciler, resume, barrier, results)
    )
    process.start()
    return process, results


def _crashed_run(root, mode):
    process, _ = _spawn(root, mode)
    process.join(TIMEOUT)
    assert process.exitcode == CRASH


def _ledger(root) -> list[str]:
    path = Path(root) / "ledger.txt"
    return path.read_text("utf-8").split() if path.exists() else []


def _resume_here(root, phase=1, reconciler=""):
    with _orchestrator(str(root), phase=phase, reconciler=reconciler) as orch:
        return _outcome(lambda: orch.resume("r1"))


@pytest.mark.parametrize(
    ("mode", "reconciler", "outcome", "sent", "state"),
    [
        ("before_in_flight", "", "paused", 0, EffectState.ESCALATED),
        ("before_send", "ledger", "paid", 1, EffectState.SUCCEEDED),
        ("before_send", "", "paused", 0, EffectState.ESCALATED),
        ("after_send", "ledger", "paid", 1, EffectState.RECONCILED),
        ("after_send", "", "paused", 1, EffectState.ESCALATED),
        ("after_receipt", "", "paid", 1, EffectState.SUCCEEDED),
        ("before_final_event", "", "paid", 1, EffectState.SUCCEEDED),
    ],
)
def test_a_crash_never_sends_twice_and_never_resends_an_unknown_outcome(
    tmp_path, mode, reconciler, outcome, sent, state
):
    _crashed_run(tmp_path, mode)
    assert _resume_here(tmp_path, reconciler=reconciler) == outcome
    assert _ledger(tmp_path) == ["r1:pay:0"] * sent
    assert FileEffectStore(tmp_path / "effects").get("r1:pay:0").state is state


def test_a_crash_during_the_reconciliation_reconciles_again_at_the_next_resume(tmp_path):
    _crashed_run(tmp_path, "after_send")
    process, _ = _spawn(tmp_path, phase=1, reconciler="crashing", resume=True)
    process.join(TIMEOUT)
    assert process.exitcode == CRASH
    assert FileEffectStore(tmp_path / "effects").get("r1:pay:0").state is EffectState.UNKNOWN
    assert _resume_here(tmp_path, phase=2, reconciler="ledger") == "paid"
    assert _ledger(tmp_path) == ["r1:pay:0"]
    assert FileEffectStore(tmp_path / "effects").get("r1:pay:0").state is EffectState.RECONCILED


def test_duplicate_resumes_racing_send_at_most_once(tmp_path):
    _crashed_run(tmp_path, "after_send")
    barrier, results = CONTEXT.Barrier(2), CONTEXT.Queue()
    processes = [
        _spawn(
            tmp_path, phase=1, reconciler="ledger", resume=True, barrier=barrier, results=results
        )[0]
        for _ in range(2)
    ]
    found = sorted(results.get(timeout=TIMEOUT) for _ in processes)
    for process in processes:
        process.join(TIMEOUT)
        assert process.exitcode == 0
    assert "paid" in found
    assert set(found) <= {"paid", "locked"}
    assert _ledger(tmp_path) == ["r1:pay:0"]


def test_an_effect_file_deleted_after_a_crash_is_never_sent_again(tmp_path):
    _crashed_run(tmp_path, "after_send")
    assert _ledger(tmp_path) == ["r1:pay:0"]
    store = FileEffectStore(tmp_path / "effects")
    assert store.get("r1:pay:0").state is EffectState.IN_FLIGHT
    store._path("r1:pay:0").unlink()
    assert store.get("r1:pay:0") is None
    outcome = _resume_here(tmp_path)
    assert _ledger(tmp_path) == ["r1:pay:0"]  # 0 extra send
    assert outcome == "paused"
    assert FileEffectStore(tmp_path / "effects").get("r1:pay:0").state is EffectState.ESCALATED


def test_an_effect_file_deleted_after_success_is_never_sent_again(tmp_path):
    _crashed_run(tmp_path, "after_receipt")
    store = FileEffectStore(tmp_path / "effects")
    assert store.get("r1:pay:0").state is EffectState.SUCCEEDED
    store._path("r1:pay:0").unlink()
    outcome = _resume_here(tmp_path)
    assert _ledger(tmp_path) == ["r1:pay:0"]
    assert outcome == "paused"
