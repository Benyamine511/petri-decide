# Idempotent external effects

A resumption replays the step that was in progress: the engine is **at least once**. For
an executor without side effect (a model call, a computation) that is harmless; for a
payment, an e-mail, a message published on a queue or a write to another system, the
effect could happen twice. petri-decide gives each execution a stable key and keeps a
**receipt** of it; it does not, and cannot, promise exactly-once execution end to end:
that needs the cooperation of the external system, explained below.

For an explicit lifecycle with reconciliation and human review of unknown outcomes,
give `Idempotent` an effect store instead of a receipt store: see
[External effects: lifecycle, reconciliation, human review](effects.md).

## The idempotency key

Every executor receives `task.idempotency_key` (0.7.0):

```text
run_id:transition:n
```

`n` is the number of executions of that transition already **completed** in the run (a
success or a business outcome; a failure takes `on_failure` and does not count). So the
key is the same on a retry after a failure and on a resumption after a crash, and another
one at the next iteration of a loop. It never contains an attempt number. Send it to the
external API as its idempotency key (the `Idempotency-Key` header of most payment APIs,
a message identifier, a unique column).

## Receipts: `Idempotent`

<!-- doc-test: fragment (context variables: charge, your payment function) -->
```python
from petri_decide import FileReceiptStore, Idempotent, Orchestrator

receipts = FileReceiptStore("receipts/")  # next to the checkpoints
orch = Orchestrator(
    "workflow.yaml",
    executors={"bank": Idempotent(charge, receipts)},
)
```

For each execution, the wrapper:

1. reads the receipt of the key: a **completed** receipt is returned as the output,
   without calling the executor (a business `Outcome` is replayed too);
2. otherwise records the call **in flight** (atomic, synced write), calls the executor,
   then stores the output as a **completed** receipt (atomic, synced write) before
   returning it.

Options: `key=lambda task: task.data["invoice"]` appends a business key (an invoice, a
message identifier) to the execution's key; `on_unknown` decides what to do with a call
found in flight (below).

The receipts live in a `FileReceiptStore` (one JSON file per key, folder `0700`, files
`0600`, written to a temporary file, synced, renamed): they hold the outputs in clear,
like the checkpoints. To keep them in your database, implement the `ReceiptStore`
protocol (`get`, `begin`, `complete`, `release`): each write must be atomic and durable
before returning (a single-row upsert in a transaction). `MemoryReceiptStore` is for
tests.

An executor that **knows** its effect did not happen (amount refused before any debit,
validation error) raises `NotExecuted`: the call is released and the next attempt calls
again.

Since ADR 0004, recording a call in flight is atomic (`begin_if_absent` of the built-in
receipt stores): of two calls racing on one key, only one calls the executor; the other
returns the stored output if the first completed, or raises `OutcomeUnknown`. A custom
store without `begin_if_absent` keeps the earlier read-then-write, safe under the run
claim.

## The remaining window, precisely

| A process stops... | Receipt found on the next attempt | What happens |
|---|---|---|
| before the call is recorded in flight | none | the executor is called: one effect |
| after the call is recorded, before the external system is reached | in flight | **unknown** to the wrapper: see `on_unknown` |
| after the external system acted, before the receipt is stored | in flight | **unknown**: see `on_unknown` |
| after the receipt is stored (before the checkpoint) | completed | the stored output is returned: no second call |
| during the resumption itself | the same cases | the same rules apply at each attempt |

The two middle rows cannot be told apart from inside the process. `on_unknown`:

- `"fail"` (default): the call is **not** repeated. The wrapper raises `OutcomeUnknown`
  (an `ExecutionError`: the net takes `on_failure`), whose message gives the key. Route
  `on_failure` to a reconciliation state (`to_reconcile`, a review): a person, or a
  reconciliation job, asks the provider what happened to that key. No double effect, at
  the cost of a manual check after a crash at the wrong moment.
- `"retry"`: the call is repeated **with the same key**. Safe only if the external API
  deduplicates on that key (it returns the first result instead of acting again); then
  the run completes without human help.

An exception from the executor other than `NotExecuted` (timeout, connection reset after
sending) also leaves the call in flight: the request may have reached the provider.

**Responsibilities of the external system.** For a true at-most-once effect, the
provider must accept an idempotency key and keep it at least as long as your runs can be
resumed. Without that, petri-decide guarantees that a completed call is never repeated
and that an interrupted one is reported, not that the provider acted only once.

## The transactional outbox (databases, message queues)

When the effect is a write to **your** database or a message for a queue, a stronger
pattern removes the window: the *transactional outbox*.

1. In **one database transaction**, the executor writes the business change (the order
   becomes `paid`) **and** an `outbox` row holding the message to publish, with the
   idempotency key as its primary key. Either both are stored, or neither.
2. A separate relay reads the unpublished `outbox` rows, publishes them to the queue or
   calls the external API with the row's key, then marks them published.
3. Consumers deduplicate on the key (the relay can publish twice after a crash between
   publishing and marking).

<!-- doc-test: fragment (context variables: db, a DB-API connection) -->
```python
def record_payment(task):
    with db:  # one transaction: both rows or none
        db.execute(
            "INSERT INTO outbox (key, topic, payload) VALUES (?, ?, ?) "
            "ON CONFLICT (key) DO NOTHING",
            (task.idempotency_key, "payment.requested", str(task.data["amount"])),
        )
        db.execute(
            "UPDATE orders SET status = 'payment_requested' WHERE id = ?", (task.data["order"],)
        )
    return {"queued": task.idempotency_key}
```

Replaying this executor is harmless (`ON CONFLICT DO NOTHING` on the key), so it does not
even need `Idempotent`; the external effect itself is moved to the relay, which is
retried until it succeeds.

## Unreadable receipts

If a receipt cannot be read (damaged file, permissions), `Idempotent` raises
`ReceiptError`. Since the production hardening work, this error leaves `run` or `resume`
and stops the run, even when the transition has an `on_failure` branch: that branch is
not taken. The checkpoint stays unfinished and the executor is not called, so nothing is
sent again. Before, the error was treated as a failure of the executor and the net
followed `on_failure`. The same applies to an unreadable effect record or per-run list
of begun effects ([External effects](effects.md)).

**Operator recovery.**

1. Find the receipt folder of the `Idempotent` executor and the file of the key (one
   JSON file per key, named by a hash of the key).
2. Find why it cannot be read: permissions or owner, disk, or damaged content. Fix the
   permissions, or restore the file from a backup or a copy.
3. Do not delete the receipt to get past the error: a deleted receipt reads as "never
   called", and the executor would be called again.
4. Resume the run (`resume`). If the receipt cannot be restored, check with the provider
   what happened to that key before deciding how to continue.

## What is not covered

- Receipts are not signed: whoever can write the receipt folder can change a stored
  output. Protect it like the checkpoints (same owner, `0600`).
- Receipts are not purged by `retention`: delete them with your checkpoints, once the
  provider no longer accepts the key either (same for effect records).
- With a receipt store, an unknown outcome is neither reconciled nor queued for review:
  use an effect store ([lifecycle](effects.md)); `production-strict` requires one
  (check `effect_without_lifecycle`).
- The run lock (one active run per `run_id`) prevents two processes from executing the
  same key at the same time on one machine or a shared file system; across machines, the
  receipt store must provide that exclusion itself (a unique constraint on the key).
