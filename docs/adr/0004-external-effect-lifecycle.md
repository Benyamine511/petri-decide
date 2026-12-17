# 0004 — External effects as a native lifecycle with an UNKNOWN state and reconciliation

## Context

`Idempotent` (0.7.0) records a receipt `in_flight` before an effect and `done` after; an
`in_flight` receipt raises `OutcomeUnknown` and is never replayed by default. There was no
reconciliation, no human-review path for unknown effects, no age metrics, and `get` then
`begin` was not atomic (safe only under the run claim). A timeout of the OpenAI-compatible
executor was an ordinary failure, although the request may have reached the provider.

## Decision

**A separate, opt-in `EffectStore`** (`get`, `put`, `records`) rather than new methods on
`ReceiptStore`: extending that protocol would break every third-party receipt store and
silently change what `Idempotent(executor, FileReceiptStore(...))` does. `Idempotent`
chooses the lifecycle when its store is an effect store; a receipt store keeps the 0.8.1
behavior. `FileEffectStore` uses the file names of `FileReceiptStore` (`sha256(key)[:40]`)
and reads 0.8.1 receipts in place (`done` → SUCCEEDED, `in_flight` → IN_FLIGHT); it rewrites
a receipt only when the effect changes state. `MemoryEffectStore` is for tests.

**One record per idempotency key, format `petri-decide/effect@1`**, with a version,
the fencing token of its last writer, an attempt counter, the stored result, the error
**type** only (never a message), a bounded history (32 entries) and the resolution of a
human. Each write is a compare-and-set on the version (`EffectConflictError` otherwise),
atomic and synced (temporary file, `fsync`, rename, folder `fsync`; `0700`/`0600`; an OS
lock makes the compare-and-set exclusive between processes of one host).

**State machine** (`petri_decide.effects.TRANSITIONS`, an illegal transition raises
`EffectTransitionError` before anything is written):

```text
PLANNED ──> IN_FLIGHT ──> SUCCEEDED ─────────────┐
               │  ├────> FAILED_PERMANENT        ├──> COMPENSATED
               │  ├────> FAILED_RETRYABLE ──> IN_FLIGHT (same key)
               │  └────> UNKNOWN ──> RECONCILED ─┘
               │                ├──> FAILED_PERMANENT / FAILED_RETRYABLE
               │                └──> ESCALATED ──> SUCCEEDED / FAILED_PERMANENT
               │                                   / FAILED_RETRYABLE / COMPENSATED
```

Mapping to the brief's names: NOT_STARTED = no record (or PLANNED); COMPLETED =
SUCCEEDED or RECONCILED; RECONCILING = the call of the reconciler on an UNKNOWN record
(not stored: a crash during it leaves UNKNOWN, reconciled again); NEEDS_HUMAN = ESCALATED.

**Rules.** IN_FLIGHT is written, with the key and the run's lease token, **before** the
executor is called. An exception other than `NotExecuted`/`EffectRejected` (timeout,
connection reset) makes the effect UNKNOWN. A record found IN_FLIGHT at the next attempt
(crash) becomes UNKNOWN and is **never sent again** as such. An UNKNOWN effect is passed
to the integrator's `Reconciler` (`reconcile(record) -> Reconciliation`: succeeded with
its result, failed, not executed, unknown); without a reconciler, or when it raises or
answers unknown, the effect becomes ESCALATED: the human review queue is the set of
ESCALATED records of the store itself (one atomic write, no second file to keep in
step). The run then stops with `EffectReviewRequired` (a `RunError`), its checkpoint
unfinished; `ReviewQueue.resolve` / `petri-decide effects resolve` records the decision
(`succeeded` with a result, `failed`, `retry`, `compensated`), under the run's lease
when a coordinator is given, and the next `resume` continues from it. Every write is
fenced by the lease token of ADR 0003: a record written with a newer token refuses an
older one (`FencedOffError`), and the coordinator refuses the write of a lost lease.
Each execution emits one `effect` audit event (key fingerprinted, state, attempt, token,
error type, decision).

**Deleted records.** A record file that disappears reads as "no record", hence "never
sent". Each run therefore keeps the list of the keys it began (optional store methods
`remember_begun` / `was_begun`, `SupportsBegun`; `FileEffectStore`: one synced file per
run, SHA-256 of the keys; `MemoryEffectStore`: in memory). The key is noted before the
IN_FLIGHT record and the send. A missing record of a begun key is recorded IN_FLIGHT,
UNKNOWN then ESCALATED (human review, `by: record_missing`), never sent. The list lives
in the effect store, not in the checkpoint: the checkpoint is written after the step,
so it cannot know an effect begun during the step that crashed. Residual limit: if the
list is lost with the record (store folder restored from an older copy or deleted, both
files deleted), or for a custom store without the list, the effect reads as never sent.
Consequence: a crash after the note and before the IN_FLIGHT record, where nothing was
sent, now also ends in human review instead of a send.

**Keys** are unchanged: `run_id:transition:n` (plus the business key of `key=`), the same
on every attempt, so the provider can deduplicate; `OpenAICompatible(idempotency_header=...)`
sends it. Keeping the key keeps the 0.8.1 receipts valid.

**`production-strict`** adds the check `effect_without_lifecycle`: an `Idempotent` over a
receipt store or an in-memory effect store, or with `on_unknown="retry"`. An effect
store without a reconciler is accepted (unknown outcomes go to human review).

**Not built:** the reference transactional outbox. It needs the business write and the
outbox row in one database transaction, which petri-decide does not own with file
stores; the pattern stays documented (docs/idempotency.md) and is deferred to the
database adapters (ADR 0007). Coordinated retention of effect records with checkpoints
and expiry deadlines after which an effect needs a human are not built either: records
are kept until deleted with the checkpoints; `effects summary` gives the age of the
oldest open effect to alert on.

## Consequences

Guarantee, stated as such in docs/effects.md: **at most one send attempt per
idempotency key under a valid lease, plus reconciliation**: a new attempt with the same
key is made only once the previous one is known not to have taken effect (the executor
raised `NotExecuted`, the reconciler answered not executed, or a person decided
`retry`). An interrupted effect ends succeeded, failed, reconciled, compensated or
explicitly waiting for a person, never silently forgotten or resent. **Not guaranteed:**
exactly-once end to end (needs the provider to deduplicate on the key), the truth of a
reconciler's or a person's answer, exclusion across machines (the file stores and the
coordinator are one-host), and the absence of a duplicate when `on_unknown="retry"` is
chosen against a provider that does not deduplicate. Measured cost per effect on the
reference machine (benchmarks/effect_costs.py, 300 effects, 3 passes): p50 0.77–0.80 ms
with `FileEffectStore` (0.68–0.74 ms with `FileReceiptStore`), 0.95–0.97 ms under a
lease.

## Status

Accepted (implemented in 0.9.0).
