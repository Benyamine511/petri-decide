# External effects: lifecycle, reconciliation, human review

A payment, an e-mail or a message sent to another system must not happen twice, and must
not be forgotten when a process stops at the wrong moment. Since 0.9.0
(ADR 0004), wrapping such an executor in `Idempotent` with an **effect store**
gives each effect an explicit, durable lifecycle. For the idempotency key and the
receipts of 0.7.0, see [Idempotent external effects](idempotency.md).

## What is guaranteed, and what is not

**At most one send attempt per idempotency key under a valid lease, plus
reconciliation.** Precisely:

- the effect is recorded IN_FLIGHT, with its key and the run's lease token, **before**
  the executor is called (atomic, synced write);
- a new attempt with the same key is made only once the previous one is known not to
  have taken effect: the executor raised `NotExecuted`, the reconciler answered "not
  executed", or a person decided `retry`;
- an effect whose outcome is not known (crash during the call, timeout, connection
  reset) becomes UNKNOWN and is **never sent again blindly**: it is reconciled, or waits
  for a person, and the run pauses in a clear state;
- a completed effect is never sent again: its stored result is returned;
- before its IN_FLIGHT record, the key is noted in a per-run list of the effects the run
  began (`<sha256(run_id)[:40]>.begun` in the `FileEffectStore` folder, the SHA-256 of
  each key). If the record is missing later (its file deleted), the effect is **not**
  taken for "never sent": it goes to human review (ESCALATED) and the run pauses. A
  crash between that note and the IN_FLIGHT record, before anything was sent, also ends
  in human review.

**Not guaranteed:**

- exactly-once end to end: that needs the provider to deduplicate on the key (send it,
  below) and to keep it as long as your runs can be resumed;
- that the reconciler's or the person's answer is true: petri-decide records it;
- exclusion across machines: `FileEffectStore` and `FileRunCoordinator` serve the
  processes of one host on a local disk. Without a run coordinator the writes are not
  fenced by a token and rely on the run claim;
- a missing record when the per-run list is lost too: if the effect store folder is
  restored from a copy older than the send, or deleted, or if the `.begun` file is
  deleted together with the record, the effect reads as never sent and is sent. Keep
  the effect store with the same backup policy as the checkpoints, and do not delete
  files of runs that can still be resumed;
- records written before the per-run list existed (point 6 before this change) have no
  list: if their record file is deleted, the effect reads as never sent and is sent
  again;
- a custom effect store that does not keep the per-run list (optional
  `remember_begun` / `was_begun`, `SupportsBegun`): a deleted record reads as never sent;
- an executor that sends, then raises `NotExecuted`: `NotExecuted` relies on the
  executor's word that nothing happened. The effect becomes FAILED_RETRYABLE, and a net
  that retries the step sends it again. Raise `NotExecuted` only when the executor knows
  the effect did not happen; raise another exception (or nothing) otherwise, which
  makes the effect UNKNOWN;
- no duplicate with `on_unknown="retry"` (an unknown outcome is sent again with the same
  key): choose it only if the provider deduplicates; `production-strict` refuses it.

## Use

<!-- doc-test: fragment (context variables: charge, your payment function; ledger, your client of the provider) -->
```python
from petri_decide import (
    FileEffectStore,
    FileRunCoordinator,
    Idempotent,
    Orchestrator,
    Reconciliation,
)


class BankReconciler:
    def reconcile(self, record):  # record.key is the idempotency key sent to the bank
        payment = ledger.find(record.key)
        if payment is None:
            return Reconciliation.not_executed()
        if payment.status == "settled":
            return Reconciliation.succeeded({"payment": payment.id})
        if payment.status == "refused":
            return Reconciliation.failed()
        return Reconciliation.unknown()


orch = Orchestrator(
    "workflow.yaml",
    executors={
        "bank": Idempotent(charge, FileEffectStore("effects/"), reconciler=BankReconciler())
    },
    coordinator=FileRunCoordinator("leases/"),
)
```

The reconciler is optional: without it, every unknown outcome goes to human review. It
must never answer "succeeded" or "not executed" without having checked with the provider;
when the provider cannot tell, answer `Reconciliation.unknown()`. An exception it raises
sends the effect to human review (its type only is recorded).

## The states

| State | Meaning | Next |
|---|---|---|
| (no record), `PLANNED` | not sent | IN_FLIGHT |
| `IN_FLIGHT` | written before the send | SUCCEEDED, FAILED_RETRYABLE (`NotExecuted`), FAILED_PERMANENT (`EffectRejected`), UNKNOWN; found at resumption: UNKNOWN |
| `SUCCEEDED`, `RECONCILED` | done; the result is stored and returned | COMPENSATED |
| `FAILED_RETRYABLE` | known not to have taken effect | IN_FLIGHT again, same key |
| `FAILED_PERMANENT` | failed for good: the execution raises `EffectRejected` (a `NotExecuted`: the net takes `on_failure`) | — |
| `UNKNOWN` | outcome not known | reconciled: RECONCILED, FAILED_PERMANENT, FAILED_RETRYABLE; otherwise ESCALATED |
| `ESCALATED` | waits for a person (the review queue) | SUCCEEDED, FAILED_PERMANENT, FAILED_RETRYABLE, COMPENSATED |
| `COMPENSATED` | undone by a compensating action outside petri-decide | — |

Any other transition raises `EffectTransitionError` and nothing is written. Each
execution emits an `effect` audit event (fingerprint of the key, state, attempt, lease
token, error type, decision): no content, no error message.

## Human review

When an effect is ESCALATED, the run stops with `EffectReviewRequired` (its `keys`
attribute names the effects); its checkpoint stays unfinished. A person checks with the
provider, then records the decision and resumes:

```text
petri-decide effects list effects/
petri-decide effects show effects/ KEY
petri-decide effects resolve effects/ KEY --as succeeded --by ops-1 --value '{"payment": "p-1"}' --leases leases/
petri-decide resume workflow.yaml RUN_ID --checkpoints checkpoints/
```

`--as`: `succeeded` (the result given with `--value` becomes the output of the step),
`failed`, `retry` (the effect is sent again **with the same key**: only when the person
established it did not take effect) or `compensated`. `--by` and `--note` are kept in the
record: no personal data. `--leases` writes the decision under the run's lease, so it
cannot race a worker. An effect written under a **run coordinator's** lease is refused
by `resolve` without `--leases`, so a decision cannot be written while a worker holds the
run. The record says where its token comes from (field `leased`): without a coordinator,
the 0.8.1 run lock gives token 1, which is not a lease, and such an effect is resolved
without `--leases`. A `--leases` directory that does not exist is refused (no folder is
created). For an effect written under a lease, a `--leases` directory that holds no
lease file of its run is refused too, so a hand-made empty directory does not pass.
Limit: records written before the `leased` field have no origin; they are taken as
written under a lease only if their token is above 1, so an older effect written under
the first lease of its run (token 1) can still be resolved without `--leases`. In
Python: `ReviewQueue(store).pending()`, `.resolve(key, "failed",
by="ops-1")`. `petri-decide effects summary effects/ --json` counts the effects by state
and gives the age of the oldest open one (UNKNOWN, ESCALATED, IN_FLIGHT): alert on it.

An unreadable effect record, or an unreadable per-run list, raises `ReceiptError` out of
`run` or `resume`: the run stops for an operator, even when the transition has an
`on_failure` branch, which is not taken. Nothing is sent. Repair or restore the file,
then resume.

## Sending the key to the provider

| Executor | Idempotency key sent |
|---|---|
| `OpenAICompatible` | with `idempotency_header="Idempotency-Key"` (or the header name of the provider); the SHA-256 of the key (`sha256:<hex>`) when it is not printable ASCII or longer than 255 characters. Whether the provider deduplicates is up to it |
| `PydanticAIExecutor` | not sent (not wired) |
| your function | read `task.idempotency_key` and pass it to the API (header, message identifier, unique column) |

A timeout of `OpenAICompatible` makes the effect UNKNOWN (the request may have reached
the server). Its worker thread finishes on its own; beyond `max_abandoned_calls` (16)
such threads still alive, a new call is refused with `NotExecuted` before anything is
sent.

## Writing your own effect store or reconciler

Implement `EffectStore` (`get`, `put` as a compare-and-set on `record.version`,
`records`) and run `EffectStoreContract`; run `ReconcilerContract` against your
reconciler ([Conformance kit](conformance.md)). Also implement `remember_begun(run_id,
key)` and `was_begun(run_id, key)` (`SupportsBegun`, optional): the list must be durable
before `remember_begun` returns. Without them, a deleted record reads as never sent.

## Compatibility

`Idempotent` with a receipt store behaves as in 0.8.1. `FileEffectStore("receipts/")`
reads the receipts of 0.8.1 in place: a completed receipt is SUCCEEDED, one in flight is
IN_FLIGHT (so UNKNOWN at the next attempt). Measured cost per effect on the reference
machine (`benchmarks/effect_costs.py`): p50 about 0.8 ms with `FileEffectStore` (0.7 ms
with `FileReceiptStore`), about 1 ms under a lease. The per-run list adds one synced
write per new effect: measured per run on the reference workflow (200 runs, 3 passes,
file checkpoints), p50 7.15–7.38 ms with the list against 6.68–6.95 ms without.
