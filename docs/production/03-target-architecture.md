# 03 — Target architecture

Status: **Proposed** (step 2 of the production-hardening plan). Nothing in this document
is implemented yet unless it says "exists today". Decisions are recorded as ADRs in
[`docs/adr/`](../adr/README.md); the order of work is in [04-roadmap.md](04-roadmap.md).

## 1. Goals and non-goals

Goals:

- keep the core identity: Petri nets proven before execution, a deterministic engine,
  routing by a local non-generative decision model with conformal calibration, budgets,
  guards, a signed audit, checkpoints and idempotent effects;
- make every durability and concurrency guarantee **checkable in code and tests**
  (versions, fencing tokens, effect states), not only described;
- support several worker processes, and later several hosts, **without** changing how a
  workflow is written or proven;
- keep `pip install petri-decide` light (PyYAML only); heavy pieces are extras.

Non-goals: exactly-once external effects (impossible without the provider's
cooperation), detecting 100 % of personal data, a hosted service, an async rewrite or
microservices without a measurement that requires them (brief, principle 12).

## 2. Logical layers

```text
API / CLI / workers            Orchestrator.run / resume / run_many, petri-decide CLI,
        |                      a worker loop that picks runs (new, optional)
        v
Run coordinator                claim(run_id, lease) -> Claim(token, expires_at)
  (library component,          renew(claim) / release(claim)
   not a service)              save(run_id, state, expected_version, claim) -> version
        |                      load(run_id) -> (state, version); orphan detection;
        |                      deadlines and run-level budgets
        v
Deterministic Petri engine     net/engine.py (exists today: pure step functions shared
        |                      with the verifier); decisions recorded before effects
        v
Controlled executors           validation -> egress guard -> deadline -> call budget ->
        |                      effect record (idempotency key) -> call -> result
        |                      classification -> output guard
        v
Transactional storage          runs + checkpoints (versioned), audit events, receipts /
        |                      effect states, outbox; one transaction when they share a
        |                      backend
        v
Reconciliation, audit anchoring, metrics and alerts (background, bounded)
```

### 2.1 Run coordinator

A new protocol, `RunCoordinator`, that extends the current `CheckpointStore` /
`SupportsClaims` contract (ADR 0003):

```text
claim(run_id, lease_seconds) -> Claim        # raises RunLockedError if a live lease exists
renew(claim) -> Claim                        # raises LeaseLost if the token is no longer current
release(claim) -> None
load(run_id) -> Versioned[state] | None      # state + version
save(run_id, state, expected_version, claim) -> new_version
                                             # refused (StaleWrite) if version or token differ
list_runs(), purge(...), orphans(older_than) # orphan = unfinished run with expired lease
```

- **Fencing token**: a strictly increasing integer per `run_id`, incremented by every
  successful `claim`; every mutation carries it; the store refuses a token lower than
  the current one. This is what stops an old worker (lost lease, partition, long GC
  pause) from overwriting newer state, the gap shown by probe P4 in
  `01-reconnaissance.md`.
- **Version / compare-and-swap**: every `save` states the version it read; a mismatch is
  refused. It also gives each checkpoint a **generation**, which is what supports
  checkpoint freshness together with a terminal `run_finished` in
  `verify_audit` (ADR 0009).
- **Leases**: a worker renews before half of the lease has elapsed; if a renewal fails,
  the worker stops before its next side effect (it must not call an executor without a
  live lease). A lease is time-based, so clocks matter: the reference implementations
  use the **database clock** (PostgreSQL) or a monotonic local clock (file/SQLite on one
  host), never two different hosts' clocks compared with each other.
- **Adapters**: `MemoryRunCoordinator` (tests), `FileRunCoordinator` (one host: OS lock
  + token and version stored in the checkpoint file, explicitly *not* distributed),
  `SqliteRunCoordinator` (one host, real transactions, standard library only; to be
  confirmed by measurement in step 3) and `PostgresRunCoordinator` (multi-host reference,
  optional extra `[postgres]`, deferred until a deployment needs it, see roadmap).
- **Compatibility**: an existing custom `CheckpointStore` keeps working through an
  adapter that provides no fencing; the `production-strict` profile refuses it when
  more than one worker is configured (ADR 0006). No public API is removed (principle 11).

### 2.2 Deterministic engine (exists today, kept)

`net/engine.py` stays the single definition of a step, used by the orchestrator and the
verifier, and has no effects. Today a decision step is checkpointed as soon as it is
taken (`Orchestrator._loop` saves after every step), so a resume re-asks the router only
if the crash falls between the `decision` event and that checkpoint; the audit then shows
two decision events for the step, possibly different with a non-deterministic model.
Target: keep this behavior (the decision step has no external effect) and document it;
the property-based tests of step 10 check that every executed path is one of the proven
paths, replays included. Effects happen only in executors and hooks.

### 2.3 Controlled executors

One wrapper, applied to every executor, in this order: input validation → egress guard
(exists) → deadline → call budget (exists for built-in executors) → effect record →
call → **result classification** → output guard (exists).

Result classes: `succeeded`, `business_outcome` (declared `outcomes`), `failed_not_executed`
(`NotExecuted`: safe to retry), `failed_retryable` (timeout before sending, HTTP 429/503
with `Retry-After` surfaced as data), `failed_permanent`, `unknown` (effect may have
happened). Retries remain **transitions of the net** (they are proven and budgeted);
the wrapper never retries on its own (exists today as a rule; kept).

Deadlines for custom executors: a thread-based deadline cannot stop arbitrary Python
code, so the framework will **report** an overrun (result `failed_permanent`, thread
accounted as abandoned, bounded number of abandoned threads before the worker refuses
new work) rather than pretend to cancel it. The same bound applies to the abandoned
threads of `openai_compat` (L6).

### 2.4 External effects

ADR 0004. Lifecycle stored per idempotency key:

```text
NOT_STARTED -> IN_FLIGHT -> COMPLETED
                    \-> UNKNOWN -> RECONCILING -> COMPLETED | FAILED | NEEDS_HUMAN
```

- `EffectStore` generalizes `ReceiptStore` with an atomic `begin_if_absent`
  (closes L3), the result of a completed effect, timestamps for age metrics and a
  retention coordinated with checkpoints.
- `UNKNOWN` is never replayed blindly. A `Reconciler` calls an integrator-supplied
  `reconcile(key) -> COMPLETED(result) | NOT_EXECUTED | STILL_UNKNOWN` (the provider
  lookup by idempotency key); after a deadline the effect becomes `NEEDS_HUMAN` and the
  run is blocked explicitly, never forgotten.
- Transactional outbox (exists as a documented pattern only): a reference
  implementation for DB-API connections, where the business write and the outbox row
  share one transaction, a relay publishes with the key and consumers deduplicate.
- Existing `Idempotent`, `MemoryReceiptStore`, `FileReceiptStore` keep working;
  `in_flight` maps to `IN_FLIGHT`/`UNKNOWN`.

### 2.5 Transactional storage and write ordering

When state, audit, effects and outbox share a backend (SQLite, PostgreSQL), one step
commits them in **one transaction**. When they do not (file checkpoints + JSONL audit,
the default today), the order is fixed and documented, so that every crash leaves a
recoverable state:

1. effect record `IN_FLIGHT` (durable) before the external call;
2. effect result `COMPLETED` (durable) after the call;
3. audit events of the step (fail-closed, exists);
4. checkpoint with a new version (exists, plus version and token).

A crash between any two points leads to a replay that the effect store answers
(`COMPLETED` → stored result; `IN_FLIGHT` → `UNKNOWN`), and to audit events marked as
replayed (exists).

Durable formats get an explicit envelope (ADR 0005): `format`, `format_version`,
`writer` (package version), `config_hash`, `migrated_from`; readers accept N−1 (and
N−2 where possible), refuse unknown future versions with a clear error, and migrations
are explicit functions with fixtures.

### 2.6 Audit integrity and anchoring

The per-run HMAC chain, key ids, rotation and downgrade checks stay (exist). Added:

- `run_finished` is terminal for `verify_audit`: any later event of the same run is an
  error;
- the checkpoint carries its generation and the `last_hash` of the audit at save time
  (`last_hash` exists today); resume refuses a checkpoint whose generation is lower than
  the coordinator's (ADR 0009);
- an `AnchorSink`: periodic, dated, never-overwritten exports of the heads of every
  instance, chained to the previous export, written to an append-only destination
  (local append-only directory first; WORM object storage as an optional adapter,
  deferred); verification compares against the last anchor; the remaining rollback window
  (between two anchors) is documented.

### 2.7 Data protection (defense in depth)

ADR 0008. The decision model routes; it is **not** the only PII barrier:

1. **Explicit classification**: `Sensitive[T]` (Pydantic-compatible annotation) with
   levels `public`, `internal`, `personal`, `sensitive`, `secret`. A classified value
   is protected even if every detector is off or misses it.
2. **Destination policy**: per executor / destination, which levels may leave, and what
   happens otherwise (`block`, `redact`, `pseudonymize`, `review`).
3. **Detectors** (exist): rules + optional ML, fail-closed, as a second layer for
   unclassified free text.
4. **Egress and output guards** (exist): last checks, unchanged.

Prompt injection cannot change the policy: policies come from configuration and code,
never from content; routers are classifiers.

Encryption at rest (envelope encryption of checkpoints and receipts) and key management
go through a `KeyProvider` interface (environment variable provider by default; KMS or
vault adapters deferred until needed, ADR 0007), with crypto-shredding by deleting a
run's data key.

### 2.8 Resource bounds

Bounded admission (`max_active_runs` per worker, bounded queue in the worker loop,
rejection with a clear error when full), a bound on abandoned threads, run-level
deadlines in the coordinator, and budgets per run (exists), per workflow and global. All
retries stay in the net, so "no retry bypasses a budget" remains true by construction.

### 2.9 Observability

The existing `MetricsSink` and `OtelObserver` (exist) are extended with: active,
finished, failed and resumed runs; orphan runs; leases close to expiry; writes refused
by fencing; unknown effects and their age; reconciliations; audit and anchoring errors;
queue saturation; budgets consumed; PII blocks. No content in metrics (exists as a rule).

## 3. What stays single-process, what becomes distributed, and why

| Component | Placement | Why |
|---|---|---|
| Verifier, engine, decision gate, guards, executors | **In each worker process**, unchanged | They are CPU-light per run (measured: 0.56 ms p50 for the reference workflow without persistence) and stateless between runs; distributing them would add network hops without removing any bottleneck |
| Decision models (ONNX / PyTorch) | In process, shared per worker | Loading cost is paid once per process; a remote model server is an integrator choice, not a framework requirement (assumption: no measurement of a model server was made) |
| Run coordination | **Shared store** (file lock on one host today; SQLite on one host; PostgreSQL for several hosts) | Exclusivity and fencing need one source of truth; a database row with a version and a token gives it without a new service |
| Audit | Per-process sinks + shared head/anchor | Audit is per run and chained per run; only the anchoring needs a shared, append-only destination |
| Reconciler, retention, anchoring | Background threads in a worker, or a separate CLI command run by a scheduler | They are periodic and idempotent; no always-on service is needed |

Why **no asyncio rewrite and no microservices now** (ADR 0002): the measurements in
`01-reconnaissance.md` §6 show that, on the measured box and workflow, a run costs
0.56 ms of orchestration and about 3.6 ms of synced writes; eight concurrent runs raised
throughput by only about 15 % (180 → 206 run/s) because the synced writes dominate, and
`benchmarks/load.py` shows that threads already overlap I/O-bound executors (17.5 →
134.6 run/s from concurrency 1 to 8 with 20 ms executors). An event loop would not
reduce the fsync cost; batching writes in one database transaction (group commit) would.
The trigger to revisit: a measured workload where the number of simultaneously waiting
executor calls per worker makes threads the limit (memory or scheduler), which has not
been measured.

## 4. Failure modes of the target design

| Failure | Expected behavior |
|---|---|
| Worker crash / `SIGKILL` | Lease expires; another worker claims with a higher token; replay answered by the effect store |
| Lease lost while working (partition, pause) | Renewal fails → worker stops before its next effect; any late write is refused by the fencing token |
| Store unavailable | No step without a durable save: the run stops with an error, nothing reports success (no false success) |
| Disk full / `fsync` error | Write fails, error propagates, no retry of `fsync`; the run is resumable from the previous version |
| Provider slow / down | Deadline → classified failure → net decides (`on_failure`); abandoned threads bounded |
| Effect done, result lost | `UNKNOWN` → reconciler → `COMPLETED`/`FAILED`/`NEEDS_HUMAN`; never replayed blindly |
| Detector unavailable | Configured failure policy per destination; default fail-closed (exists) |
| Checkpoint or audit corrupted / rolled back | Refused by MAC, version/generation, terminal `run_finished`, anchors; the remaining window (between anchors) is documented |
| Key compromised | Rotation with new key id; old key only for verification; revocation and re-anchoring procedure documented |

## 5. Assumptions (not measured)

- Target deployments are business workflows with tens to hundreds of runs per second,
  not millions: derived from the existing benchmarks, not from user data.
- Hosts are not expected to have synchronized clocks; designs use the database clock or
  local monotonic clocks.
- PostgreSQL ≥ 14 with `READ COMMITTED` plus explicit row locks, or `SERIALIZABLE` for
  the claim transaction, is enough for the coordinator: to be validated in step 3 with a
  real local PostgreSQL before any claim is documented.
