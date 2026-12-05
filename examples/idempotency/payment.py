"""Idempotent payment: a resumption never charges twice.

Run:  python examples/idempotency/payment.py

The "bank" below stands for a payment API that deduplicates on an idempotency key (most
of them do: Stripe, Adyen, Mollie...). The receipts are kept in a temporary folder; in
production, next to the checkpoints, or in your database (``ReceiptStore`` protocol).
"""

import tempfile
from pathlib import Path

from petri_decide import FileReceiptStore, Idempotent, NotExecuted, Orchestrator

NET = {
    "net": {
        "places": ["request", "pay", "paid", "to_reconcile"],
        "initial": {"request": 1},
        "terminal": ["paid", "to_reconcile"],
        "success": {"paid": ["charge"]},  # proven: paid only after a successful charge
        "transitions": {
            "start": {"pre": {"request": 1}, "post": {"pay": 1}},
            "charge": {
                "pre": {"pay": 1},
                "post": {"paid": 1},
                "executor": "bank",
                "max_calls": 0,
                "on_failure": "reconcile",
            },
            # Unknown outcome or refusal: a person checks with the bank, using the key.
            "reconcile": {"pre": {"pay": 1}, "post": {"to_reconcile": 1}},
        },
    },
    "executors": {"bank": {"type": "echo"}},
}

BANK: dict[str, dict] = {}  # the provider's own records, by idempotency key


def charge(task):
    """Call the payment API with the execution's idempotency key."""
    amount = task.data["amount"]
    if amount <= 0:
        raise NotExecuted("invalid amount: refused before any debit")
    key = task.idempotency_key  # sent as the API's Idempotency-Key header
    BANK.setdefault(key, {"amount": amount, "transaction": f"tx-{len(BANK) + 1}"})
    return BANK[key]


charge.sends_to_llm = False  # local code: no model call


def main() -> None:
    """Run the same payment twice (a resumption replays the step): one charge."""
    receipts = FileReceiptStore(Path(tempfile.mkdtemp()) / "receipts")
    pay = Idempotent(charge, receipts)  # on_unknown="retry" only if the API deduplicates
    for attempt in (1, 2):
        result = Orchestrator(NET, executors={"bank": pay}).run(
            "Payer la facture", data={"amount": 120}, run_id="invoice-42"
        )
        print(f"attempt {attempt}: {result.final_state} {result.output}")
    print(f"charges at the bank: {len(BANK)}")


if __name__ == "__main__":
    main()
