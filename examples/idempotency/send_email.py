"""Idempotent e-mail: one message per execution, whatever the retries.

Run:  python examples/idempotency/send_email.py

The key becomes the message identifier: a mail server or an e-mail API that keeps the
identifiers it has seen (most transactional e-mail APIs accept an idempotency key) drops
a second send. Without such a service, the receipt still prevents a second call after a
completed send; a crash during the send leaves the outcome unknown (see
docs/idempotency.md).
"""

import tempfile
from pathlib import Path

from petri_decide import FileReceiptStore, Idempotent, Orchestrator

NET = {
    "net": {
        "places": ["request", "send", "sent", "to_check"],
        "initial": {"request": 1},
        "terminal": ["sent", "to_check"],
        "success": ["sent"],
        "transitions": {
            "start": {"pre": {"request": 1}, "post": {"send": 1}},
            "send_mail": {
                "pre": {"send": 1},
                "post": {"sent": 1},
                "executor": "mailer",
                "max_calls": 0,
                "on_failure": "check",
            },
            "check": {"pre": {"send": 1}, "post": {"to_check": 1}},
        },
    },
    "executors": {"mailer": {"type": "echo"}},
}

OUTBOX: dict[str, str] = {}  # what the e-mail service accepted, by message identifier


def send(task):
    """Send the confirmation; the idempotency key is the message identifier."""
    message_id = f"<{task.idempotency_key}@petri-decide.example>"
    OUTBOX.setdefault(message_id, task.data["template"])
    return {"message_id": message_id}


send.sends_to_llm = False


def main() -> None:
    """Send the same confirmation twice in a row: one message."""
    mailer = Idempotent(send, FileReceiptStore(Path(tempfile.mkdtemp()) / "receipts"))
    for _ in range(2):
        result = Orchestrator(NET, executors={"mailer": mailer}).run(
            "Confirmer la commande", data={"template": "order-confirmation"}, run_id="order-7"
        )
        print(result.final_state, result.output)
    print(f"messages sent: {len(OUTBOX)}")


if __name__ == "__main__":
    main()
