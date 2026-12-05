"""Idempotent external effects (0.7.0): receipts, stable keys, crashes in real processes.

Red on 0.6.1: a crash after an external call (a payment) and before the checkpoint made
the resumption call it again (at least once). Rules checked:

* ``task.idempotency_key`` is ``run_id:transition:n``, ``n`` = executions of that
  transition already completed in the run: the same on a retry after a failure and on a
  resumption, another one in the next iteration of a loop, never an attempt number;
* :class:`Idempotent` stores a receipt atomically after the call and returns it instead
  of calling again; a call in flight without receipt (crash, ambiguous error) is not
  repeated (:class:`OutcomeUnknown`, which takes ``on_failure``) unless
  ``on_unknown="retry"`` (the external API deduplicates on the key); an executor that
  raises :class:`NotExecuted` states that nothing happened, and the next attempt calls;
* crashes of a real process before the call, after the call, after the receipt and
  during the resumption never execute the payment twice.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import textwrap

import pytest

import petri_decide
from petri_decide import ExecutionError, Orchestrator, Outcome

PAYMENT_NET = {
    "net": {
        "places": ["request", "pay", "paid", "payment_failed"],
        "initial": {"request": 1},
        "terminal": ["paid", "payment_failed"],
        "success": {"paid": ["charge"]},
        "transitions": {
            "start": {"pre": {"request": 1}, "post": {"pay": 1}},
            "charge": {
                "pre": {"pay": 1},
                "post": {"paid": 1},
                "executor": "bank",
                "max_calls": 0,
                "on_failure": "charge_failed",
            },
            "charge_failed": {"pre": {"pay": 1}, "post": {"payment_failed": 1}},
        },
    },
    "executors": {"bank": {"type": "echo"}},
}


def local(fn):
    fn.sends_to_llm = False
    return fn


# -- idempotency key ---------------------------------------------------------------------


def test_the_key_is_stable_across_retries_and_moves_on_in_a_loop():
    seen = []
    config = {
        "net": {
            "places": ["s", "again", "done", "budget", "used"],
            "initial": {"s": 1, "budget": 3},
            "terminal": ["done"],
            "budgets": [{"pool": "budget", "used": "used"}],
            "transitions": {
                "act": {
                    "pre": {"s": 1},
                    "post": {"again": 1},
                    "executor": "x",
                    "max_calls": 0,
                    "on_failure": "retry",
                },
                "retry": {"pre": {"s": 1}, "post": {"again": 1}},
                "loop": {
                    "pre": {"again": 1, "budget": 1},
                    "post": {"s": 1, "used": 1},
                    "priority": 1,
                },
                "stop": {"pre": {"again": 1}, "post": {"done": 1}},
            },
        },
        "executors": {"x": {"type": "echo"}},
    }

    @local
    def executor(task):
        seen.append(task.idempotency_key)
        if len(seen) == 2:
            raise ExecutionError("transient")
        return "ok"

    Orchestrator(config, executors={"x": executor}).run("go", run_id="r1")
    # success (n=0), failure (n=1), retry of the same execution (n=1), next one (n=2)
    assert seen == ["r1:act:0", "r1:act:1", "r1:act:1", "r1:act:2"]


# -- the wrapper, in one process -----------------------------------------------------------


def wrapped(bank, store, **options):
    return {"bank": petri_decide.Idempotent(local(bank), store, **options)}


def test_a_receipt_is_returned_instead_of_calling_again():
    store = petri_decide.MemoryReceiptStore()
    calls = []

    def bank(task):
        calls.append(task.idempotency_key)
        return {"transfer": 120, "provider_id": "tx-1"}

    first = Orchestrator(PAYMENT_NET, executors=wrapped(bank, store)).run("pay", run_id="p1")
    again = Orchestrator(PAYMENT_NET, executors=wrapped(bank, store)).run("pay", run_id="p1")
    assert first.final_state == again.final_state == "paid"
    assert again.output == {"transfer": 120, "provider_id": "tx-1"}
    assert calls == ["p1:charge:0"]


def test_a_call_in_flight_is_not_repeated_by_default():
    store = petri_decide.MemoryReceiptStore()
    store.begin("p2:charge:0")  # a previous process crashed after starting the call
    calls = []
    result = Orchestrator(PAYMENT_NET, executors=wrapped(lambda task: calls.append(1), store)).run(
        "pay", run_id="p2"
    )
    assert result.final_state == "payment_failed" and calls == []
    assert "OutcomeUnknown" in result.errors[-1] and "p2:charge:0" in result.errors[-1]


def test_a_call_in_flight_is_repeated_with_the_same_key_when_the_api_deduplicates():
    store = petri_decide.MemoryReceiptStore()
    store.begin("p3:charge:0")
    keys = []
    result = Orchestrator(
        PAYMENT_NET,
        executors=wrapped(
            lambda task: keys.append(task.idempotency_key) or "ok", store, on_unknown="retry"
        ),
    ).run("pay", run_id="p3")
    assert result.final_state == "paid" and keys == ["p3:charge:0"]
    assert store.get("p3:charge:0").done


def test_not_executed_releases_the_call_and_an_ambiguous_error_keeps_it_in_flight():
    store = petri_decide.MemoryReceiptStore()

    def declined(task):
        raise petri_decide.NotExecuted("card declined before any debit")

    Orchestrator(PAYMENT_NET, executors=wrapped(declined, store)).run("pay", run_id="p4")
    assert store.get("p4:charge:0") is None  # nothing happened: the next attempt calls

    def timeout(task):
        raise TimeoutError("no answer from the bank")

    Orchestrator(PAYMENT_NET, executors=wrapped(timeout, store)).run("pay", run_id="p5")
    assert store.get("p5:charge:0").in_flight  # unknown: never called again by default


def test_business_outcomes_and_business_keys_are_kept():
    store = petri_decide.MemoryReceiptStore()
    config = json.loads(json.dumps(PAYMENT_NET))
    config["net"]["places"].append("review")
    config["net"]["terminal"].append("review")
    config["net"]["transitions"]["charge"]["outcomes"] = {"over_limit": "to_review"}
    config["net"]["transitions"]["to_review"] = {"pre": {"pay": 1}, "post": {"review": 1}}
    calls = []

    def bank(task):
        calls.append(1)
        return Outcome("over_limit", {"amount": 50_000})

    executors = wrapped(bank, store, key=lambda task: task.data["invoice"])
    for _ in range(2):
        result = Orchestrator(config, executors=executors).run(
            "pay", run_id="p6", data={"invoice": "INV-42"}
        )
        assert result.final_state == "review" and result.output == {"amount": 50_000}
    assert calls == [1] and store.get("p6:charge:0:INV-42").done


def test_an_output_that_cannot_be_stored_stays_unknown():
    store = petri_decide.MemoryReceiptStore()
    result = Orchestrator(PAYMENT_NET, executors=wrapped(lambda task: object(), store)).run(
        "pay", run_id="p7"
    )
    assert result.final_state == "payment_failed"
    assert store.get("p7:charge:0").in_flight  # the call happened: never repeated


def test_file_receipts_are_private_atomic_and_survive_a_new_store(tmp_path):
    store = petri_decide.FileReceiptStore(tmp_path / "receipts")
    store.begin("r:t:0")
    store.complete("r:t:0", {"transfer": 1})
    files = list((tmp_path / "receipts").iterdir())
    assert len(files) == 1 and not files[0].name.startswith(".tmp")
    if os.name != "nt":
        assert stat.S_IMODE(files[0].stat().st_mode) == 0o600
        assert stat.S_IMODE((tmp_path / "receipts").stat().st_mode) == 0o700
    again = petri_decide.FileReceiptStore(tmp_path / "receipts").get("r:t:0")
    assert again.done and again.value == {"transfer": 1}
    files[0].write_text("{not json", encoding="utf-8")
    with pytest.raises(petri_decide.ReceiptError, match="unreadable"):
        petri_decide.FileReceiptStore(tmp_path / "receipts").get("r:t:0")


# -- real processes that crash -------------------------------------------------------------

CHILD = r'''
import json, os, sys
from pathlib import Path
import petri_decide
from petri_decide import FileCheckpointStore, Orchestrator, FileReceiptStore, Idempotent

base = Path(sys.argv[1]); crash = sys.argv[2]; mode = sys.argv[3]; on_unknown = sys.argv[4]
config = json.loads((base / "net.json").read_text())
ledger = base / "ledger.jsonl"

def bank(task):
    """External payment API: appends to its ledger; deduplicates on the key if asked."""
    if crash == "before_call":
        os._exit(3)
    lines = ledger.read_text().splitlines() if ledger.exists() else []
    if not (mode == "dedupe" and any(json.loads(l)["key"] == task.idempotency_key for l in lines)):
        with ledger.open("a") as out:
            out.write(json.dumps({"key": task.idempotency_key, "amount": 120}) + "\n")
            out.flush(); os.fsync(out.fileno())
    if crash == "after_call":
        os._exit(3)
    return {"transfer": 120}
bank.sends_to_llm = False

class Store(FileReceiptStore):
    def begin(self, key):
        if crash == "before_begin":
            os._exit(3)
        super().begin(key)

    def complete(self, key, value):
        super().complete(key, value)
        if crash == "after_receipt":
            os._exit(3)

orch = Orchestrator(
    config,
    executors={"bank": Idempotent(bank, Store(base / "receipts"), on_unknown=on_unknown)},
    checkpoints=FileCheckpointStore(base / "ck"),
)
if (base / "ck" / "pay-1.json").exists():
    result = orch.resume("pay-1")
else:
    result = orch.run("pay", run_id="pay-1")
print(json.dumps({"final": result.final_state, "errors": list(result.errors)}))
'''


def child(base, crash, mode="plain", on_unknown="fail"):
    return subprocess.run(
        [sys.executable, str(base / "child.py"), str(base), crash, mode, on_unknown],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        cwd=base,
    )


@pytest.fixture
def base(tmp_path):
    (tmp_path / "net.json").write_text(json.dumps(PAYMENT_NET))
    (tmp_path / "child.py").write_text(textwrap.dedent(CHILD))
    return tmp_path


def payments(base):
    ledger = base / "ledger.jsonl"
    return ledger.read_text().splitlines() if ledger.exists() else []


def finish(base, **options):
    done = child(base, "none", **options)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.splitlines()[-1])


def test_crash_before_the_call_pays_once_on_resumption(base):
    # Killed between the checkpoint and the start of the call: nothing in flight.
    assert child(base, "before_begin").returncode == 3
    assert payments(base) == []
    assert finish(base)["final"] == "paid"
    assert len(payments(base)) == 1


def test_crash_inside_the_call_before_the_api_is_reached_is_unknown(base):
    # The wrapper cannot tell it from a crash after the API call: never repeated by
    # default (nothing paid, reported), repeated with the same key when the API dedupes.
    assert child(base, "before_call").returncode == 3
    result = finish(base)
    assert result["final"] == "payment_failed" and payments(base) == []
    assert "OutcomeUnknown" in result["errors"][-1]


def test_crash_inside_the_call_retried_on_a_deduplicating_api(base):
    assert child(base, "before_call", mode="dedupe", on_unknown="retry").returncode == 3
    assert finish(base, mode="dedupe", on_unknown="retry")["final"] == "paid"
    assert len(payments(base)) == 1


def test_crash_after_the_call_before_the_receipt_is_never_paid_twice(base):
    assert child(base, "after_call").returncode == 3
    assert len(payments(base)) == 1
    result = finish(base)  # default: the outcome is unknown, no second call
    assert result["final"] == "payment_failed" and "OutcomeUnknown" in result["errors"][-1]
    assert len(payments(base)) == 1


def test_crash_after_the_call_retried_with_the_same_key_on_a_deduplicating_api(base):
    assert child(base, "after_call", mode="dedupe", on_unknown="retry").returncode == 3
    result = finish(base, mode="dedupe", on_unknown="retry")
    assert result["final"] == "paid"
    assert len(payments(base)) == 1  # the provider recognized the key


def test_crash_after_the_receipt_replays_the_receipt(base):
    assert child(base, "after_receipt").returncode == 3
    assert len(payments(base)) == 1
    assert finish(base)["final"] == "paid"
    assert len(payments(base)) == 1


def test_crash_during_the_resumption(base):
    assert child(base, "after_call").returncode == 3
    # The resumption itself crashes, after the receipt check, before writing anything.
    assert child(base, "before_call", on_unknown="retry").returncode in (0, 3)
    assert len(payments(base)) == 1
    result = finish(base)
    assert result["final"] in ("payment_failed", "paid")
    assert len(payments(base)) == 1


@pytest.mark.parametrize(
    ("script", "line"),
    [("payment.py", "charges at the bank: 1"), ("send_email.py", "messages sent: 1")],
)
def test_examples_execute_the_effect_once(script, line):
    from helpers import EXAMPLES

    done = subprocess.run(
        [sys.executable, str(EXAMPLES / "idempotency" / script)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert line in done.stdout
