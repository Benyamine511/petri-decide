"""External effects inside orchestrated runs (roadmap point 6, ADR 0004).

An escalated effect pauses the run in a clear state (checkpoint left unfinished, audit
event, ``EffectReviewRequired``); a human resolves it through the review queue, then the
run resumes without sending the effect again blindly. Synthetic data only; the audit key
is a test constant.
"""

from __future__ import annotations

import threading
import urllib.error
from typing import Any

import pytest

from petri_decide import (
    EffectReviewRequired,
    EffectState,
    ExecutionError,
    FileCheckpointStore,
    FileEffectStore,
    FileRunCoordinator,
    Idempotent,
    NotExecuted,
    Orchestrator,
    ReviewQueue,
    RunError,
)
from petri_decide.audit.sinks import MemoryAuditSink
from petri_decide.execution import openai_compat
from petri_decide.execution.openai_compat import OpenAICompatible
from petri_decide.execution.task import Task

KEY = "synthetic-test-only-effects-key-3c5e7a9b1d3f5a7c9e1b3d5f7a9c1e3b"
CANARY = "CANARY-41d2-synthetic-person-Élise-Mauve"
TEXT = f"Rembourse la commande de {CANARY}"


def _net(on_failure: bool = True) -> dict[str, Any]:
    pay: dict[str, Any] = {
        "pre": {"start": 1},
        "post": {"paid": 1},
        "executor": "bank",
        "max_calls": 0,
    }
    transitions: dict[str, Any] = {"pay": pay}
    places = ["start", "paid"]
    if on_failure:
        pay["on_failure"] = "give_up"
        transitions["give_up"] = {"pre": {"start": 1}, "post": {"failed": 1}}
        places.append("failed")
    return {
        "net": {
            "places": places,
            "initial": {"start": 1},
            "terminal": places[1:],
            "transitions": transitions,
        }
    }


class Bank:
    """Synthetic remote side: counts the sends per key; fails while ``fail`` is set."""

    sends_to_llm = False

    def __init__(self, fail: BaseException | None = None) -> None:
        self.sent: list[str] = []
        self.fail = fail

    def __call__(self, task):
        self.sent.append(task.idempotency_key)
        if self.fail is not None:
            raise self.fail
        return {"charged": 10}


def _orchestrator(tmp_path, effect, audit, *, on_failure=True):
    return Orchestrator(
        _net(on_failure),
        executors={"bank": effect},
        checkpoints=FileCheckpointStore(tmp_path / "checkpoints"),
        coordinator=FileRunCoordinator(tmp_path / "leases"),
        audit=[audit],
        audit_key=KEY,
        audit_key_env=None,
    )


def _effect_events(audit):
    return [e for e in audit.events if e.kind == "effect"]


def _paused(tmp_path, *, on_failure=True):
    store = FileEffectStore(tmp_path / "effects")
    bank = Bank(fail=TimeoutError("synthetic timeout"))
    audit = MemoryAuditSink()
    with (
        _orchestrator(tmp_path, Idempotent(bank, store), audit, on_failure=on_failure) as orch,
        pytest.raises(EffectReviewRequired, match="paused") as caught,
    ):
        orch.run(TEXT, run_id="r1")
    return store, bank, audit, caught.value


@pytest.mark.parametrize("on_failure", [True, False])
def test_an_escalated_effect_pauses_the_run_in_a_clear_state(tmp_path, on_failure):
    store, _, audit, error = _paused(tmp_path, on_failure=on_failure)
    assert isinstance(error, RunError)
    assert error.keys == ("r1:pay:0",)
    assert "petri-decide effects" in str(error)
    assert CANARY not in str(error)
    assert store.get("r1:pay:0").state is EffectState.ESCALATED
    checkpoint = FileCheckpointStore(tmp_path / "checkpoints").load("r1")
    assert checkpoint["finished"] is False
    kinds = [e.kind for e in audit.events]
    assert "run_finished" not in kinds
    assert "fired" not in kinds  # neither pay nor give_up fired
    (event,) = _effect_events(audit)
    assert event.transition == "pay"
    assert event.reason == "escalated"
    (effect,) = event.extra["effects"]
    assert effect["path"] == ["in_flight", "unknown", "escalated"]
    assert effect["error_type"] == "TimeoutError"
    assert "r1:pay:0" not in repr(event.to_dict())  # the key is fingerprinted
    assert CANARY not in repr([e.to_dict() for e in audit.events])


def test_a_human_success_then_resume_completes_without_sending_again(tmp_path):
    store, bank, _, _ = _paused(tmp_path)
    ReviewQueue(store).resolve("r1:pay:0", "succeeded", value={"charged": 10}, by="ops-1")
    bank.fail = None
    audit = MemoryAuditSink()
    with _orchestrator(tmp_path, Idempotent(bank, store), audit) as orch:
        result = orch.resume("r1")
    assert (result.final_state, result.output) == ("paid", {"charged": 10})
    assert bank.sent == ["r1:pay:0"]
    (event,) = _effect_events(audit)
    (effect,) = event.extra["effects"]
    assert (event.reason, effect["resolved_by"], effect["decision"]) == (
        "succeeded",
        "human",
        "succeeded",
    )


def test_a_human_retry_approval_sends_once_more_with_the_same_key(tmp_path):
    store, bank, _, _ = _paused(tmp_path)
    ReviewQueue(store).resolve("r1:pay:0", "retry", by="ops-1", note="not in the provider log")
    bank.fail = None
    with _orchestrator(tmp_path, Idempotent(bank, store), MemoryAuditSink()) as orch:
        assert orch.resume("r1").final_state == "paid"
    assert bank.sent == ["r1:pay:0", "r1:pay:0"]
    record = store.get("r1:pay:0")
    assert (record.state, record.attempt) == (EffectState.SUCCEEDED, 2)


def test_a_human_failure_takes_on_failure_at_resume(tmp_path):
    store, bank, _, _ = _paused(tmp_path)
    ReviewQueue(store).resolve("r1:pay:0", "failed", by="ops-1")
    with _orchestrator(tmp_path, Idempotent(bank, store), MemoryAuditSink()) as orch:
        assert orch.resume("r1").final_state == "failed"
    assert bank.sent == ["r1:pay:0"]


def test_a_resume_before_the_resolution_pauses_again_without_sending(tmp_path):
    store, bank, _, _ = _paused(tmp_path)
    bank.fail = None
    with (
        _orchestrator(tmp_path, Idempotent(bank, store), MemoryAuditSink()) as orch,
        pytest.raises(EffectReviewRequired, match="awaits a human decision"),
    ):
        orch.resume("r1")
    assert bank.sent == ["r1:pay:0"]


def test_a_successful_effect_is_audited_and_kept(tmp_path):
    store, audit = FileEffectStore(tmp_path / "effects"), MemoryAuditSink()
    bank = Bank()
    with _orchestrator(tmp_path, Idempotent(bank, store), audit) as orch:
        assert orch.run(TEXT, run_id="r2").final_state == "paid"
    (event,) = _effect_events(audit)
    assert event.reason == "succeeded"
    (effect,) = event.extra["effects"]
    assert effect["path"] == ["in_flight", "succeeded"]
    assert effect["token"] == 1
    assert effect["attempt"] == 1
    record = store.get("r2:pay:0")
    assert record.token == 1
    for path in (tmp_path / "effects").iterdir():
        assert CANARY not in path.read_text("utf-8")


# -- OpenAI-compatible executor: timeout, Idempotency-Key, leftover threads -------------


class _Blocking:
    """Opener that blocks until released, like a server that never answers."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.calls = 0
        self.headers: list[dict[str, str]] = []

    def __call__(self, request, timeout=None):
        self.calls += 1
        self.headers.append(dict(request.header_items()))
        self.release.wait(30)
        raise urllib.error.URLError("synthetic connection closed")


def _llm(opener, **options):
    return OpenAICompatible("model-2024-01-01", timeout=0.05, opener=opener, **options)


def _view(run_id="r1"):
    view, _ = Task(run_id=run_id, text="synthetic").view("pay", 1, 0)
    return view


def test_a_timeout_leaves_the_effect_unknown_and_never_retries_it(tmp_path):
    opener = _Blocking()
    store = FileEffectStore(tmp_path / "effects")
    effect = Idempotent(_llm(opener), store)
    try:
        with pytest.raises(EffectReviewRequired, match="awaits a human decision"):
            effect(_view())
        record = store.get("r1:pay:0")
        assert record.state is EffectState.ESCALATED
        assert record.error == "ExecutionError"
        with pytest.raises(EffectReviewRequired, match="awaits a human decision"):
            effect(_view())
        assert opener.calls == 1
    finally:
        opener.release.set()


def test_the_idempotency_key_header_is_sent_when_configured():
    opener = _Blocking()
    opener.release.set()
    llm = _llm(opener, idempotency_header="Idempotency-Key")
    with pytest.raises(ExecutionError, match="unreachable"):
        llm(_view())
    with pytest.raises(ExecutionError, match="unreachable"):
        llm(_view(run_id="r é"))  # not a header-safe value: its fingerprint is sent
    plain = _llm(opener)
    with pytest.raises(ExecutionError, match="unreachable"):
        plain(_view())
    first, second, third = opener.headers
    assert first["Idempotency-key"] == "r1:pay:0"
    assert second["Idempotency-key"].startswith("sha256:")
    assert len(second["Idempotency-key"]) == len("sha256:") + 64
    assert "Idempotency-key" not in third


def test_an_invalid_idempotency_header_name_is_refused():
    with pytest.raises(ValueError, match="idempotency_header"):
        _llm(_Blocking(), idempotency_header="Bad Header\r\n")


def test_calls_left_running_after_their_deadline_are_bounded():
    opener = _Blocking()
    llm = _llm(opener, max_abandoned_calls=1)
    try:
        with pytest.raises(ExecutionError, match="deadline"):
            llm(_view())
        with pytest.raises(NotExecuted, match="still running"):
            llm(_view())
        assert opener.calls == 1  # refused before anything was sent
    finally:
        opener.release.set()
    for thread in list(llm._abandoned):
        thread.join(30)
    with pytest.raises(ExecutionError, match="unreachable"):
        llm(_view())
    assert opener.calls == 2
    assert openai_compat.DEFAULT_MAX_ABANDONED_CALLS == 16
