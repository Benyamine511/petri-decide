# 0003 — Run coordinator contract with leases, fencing tokens and versioned state

## Context

Exclusivity was an OS file lock (`FileCheckpointStore.claim`), reliable on one host
or on a file system with reliable locks, documented as not distributed. `save` did not
check the claim (probe P4: a non-holder's write was accepted), there was no lease expiry,
no version, no compare-and-swap. The brief (step 3) requires claim/renew/release with
leases, monotonic fencing tokens checked on every mutation, versioned state with CAS and
real mutual exclusion across machines. The approved scope of roadmap item 5 is **one
machine**; the PostgreSQL backend for several machines is deferred (roadmap D1).

## Decision

- A `RunCoordinator` protocol (`persistence.coordination`): `acquire(run_id, ttl) ->
  Lease(run_id, token, owner, expires_at, ttl)` (`RunLockedError` if a live lease
  exists), `renew(lease)`, `release(lease)` (`FencedOffError` for a lease that is not
  the current one), and `fenced(lease, generation=None)`: a context under which a
  durable write happens, refused unless the lease is current and live and, for a
  checkpoint, unless its generation is newer than the last one written for the run
  (generation 1 starts a new run). The check and the write happen under the run's
  exclusive lock, and a takeover takes the same lock. A stale writer is therefore
  refused whatever the clocks say.
- New errors `LeaseLostError` (a `CheckpointError`) and `FencedOffError` (a
  `LeaseLostError`). Their messages name the run, the tokens and the generations only.
- Fenced writes: every checkpoint and freshness record (`CheckpointManager.save`,
  one fenced block per checkpoint), and every idempotency receipt write
  (`Idempotent` writes under `TaskView.fenced()`).
- Renewal: a `LeaseKeeper` per run renews in a background thread every third of the
  TTL. Before each step, execution, reviewer call, audit event and durable write, it
  renews once half of the lease has elapsed. **A renewal that fails, or a local
  deadline that has passed, makes the worker stop before its next durable write or
  external effect** (`LeaseLostError`), and it stays stopped. An external call already
  in progress cannot be recalled; its receipt is fenced, and the effect lifecycle
  (ADR 0004) covers its reconciliation.
- Implementations: `MemoryRunCoordinator` (one process, tests) and
  `FileRunCoordinator` (processes of one host, local folder: `<run_id>.fence` holds the
  last token, written with `fsync` of the file and of the folder at each acquire;
  `<run_id>.lease` holds the current lease and generation, rewritten in place without
  `fsync`; `<run_id>.mutex` is the OS lock held during each operation, including the
  write). A torn or lost `.lease` (killed process, power cut) reads as "no live lease"
  and keeps the token of `.fence`, so tokens never go back. **Limit:** deleting both
  `<run_id>.fence` and `<run_id>.lease` (by hand, or by removing the folder) starts the
  run's tokens again at 1. A process still holding an older lease of that run could then
  hold the same token as the new holder, and the coordinator could not tell them apart.
  Do not delete these files while a process may still run the run; to reset a
  coordinator folder, stop its processes first. Effect records (ADR 0004) keep the token
  of their last writer and refuse a lower one, so after such a reset a run with effects
  is refused (`FencedOffError`) rather than written by a stale holder. Keeping the highest
  token in a second file would not remove the limit (that file can be deleted too), so it
  was not added.
- **Clocks.** Leases are dated by the wall clock (`time.time`), shared by the processes
  of one host. The worker measures its own deadline with a monotonic clock started
  before each acquire or renewal. A wall-clock jump forward ends leases early: the old
  holder is fenced off, never corrupted. A jump backward delays the takeover of a
  crashed holder. Two hosts' clocks are never compared. Both clocks are injectable
  (`clock=`, `monotonic=`), and the tests drive them by hand.
- **One lock mechanism.** Without a coordinator, the orchestrator uses the store's run
  lock through `StoreClaimCoordinator`. It is the same lock, with the same
  `RunLockedError` and messages as 0.8.1, never expires, and has no cross-process token.
  With a coordinator, the store's claim is not used by runs.
- **production-strict**: a checkpoint store requires a coordinator (check
  `checkpoints_without_coordinator`, waivable with a justification). Resumption needs a
  durable store under the profile, and resumption, `run_many` and several processes
  are where two workers meet on one run.

### Files rather than SQLite (measured)

`benchmarks/coordinator_backends.py` compares `FileRunCoordinator` with a minimal
SQLite prototype that follows the same rules (WAL, `synchronous=FULL`, one
`BEGIN IMMEDIATE` per operation, kept open during the fenced write). Three runs on the
reference box (local disk, Linux):

| Measure (p50) | Files + OS locks | SQLite WAL prototype |
|---|---|---|
| acquire + release | 0.54–0.59 ms | 0.07–0.09 ms |
| renew / fenced write (empty) | 0.08 ms | 0.03–0.04 ms |
| checkpoint save, fenced (plain 0.27–0.30 ms) | 0.40–0.43 ms | 0.32–0.34 ms |
| 8 threads, 8 runs, fenced checkpoint saves | 2 291–2 569 /s | 1 983–2 278 /s |
| reference workflow, 300 runs, sequential (none: 162–174 run/s) | 124–135 run/s | 134–144 run/s |
| reference workflow, 300 runs, `run_many(concurrency=8)` (none: 188–203 run/s) | 115–139 run/s | 78–83 run/s |

SQLite is cheaper per operation and was also faster for sequential runs (134–144 run/s
against 124–135 run/s with files in the table above). Its prototype is **not** a complete
implementation of the contract: its fenced write checked the token and the expiry but
not the generation (a complete version adds that check to the same transaction). But it
has a single write lock for the whole database, held during each fenced checkpoint
write. All runs therefore queue behind one another,
and throughput falls under concurrency (30–40 % lower than files with 8 parallel
runs). Per-run OS locks let different runs write in parallel. Files also keep the
layout, permissions and diagnostics of `FileCheckpointStore`, with no extra
dependency. **Choice: files.** The rename of the `.lease` record was replaced by an
in-place rewrite after a first measurement: 0.17 ms to 0.08 ms per renewal or fenced
write. It is safe because a damaged record only means "no live lease".

## Consequences

Stale writers are refused by construction where the coordinator is used (probe P4
closed for coordinated runs). The cost is measured with
`benchmarks/persistence_costs.py` (file checkpoints, memory audit, 300 runs, three
runs): +1.6 ms per run at p50; 131–133 run/s instead of 169–172 sequentially; 131–137
instead of 191–198 run/s at concurrency 8. File coordination is single-host and
documented as such. Custom stores keep working without a coordinator (no fencing), but
`production-strict` refuses them without one. The checkpoint format does not change:
token and generation live in the coordinator's files.

Limits: the store's purge does not see leases (default retention only purges finished
runs); a crashed holder blocks its run until its TTL; a PostgreSQL coordinator for
several hosts, and a single transaction for state + audit + receipts, are deferred
(roadmap D1).

## Status

Accepted for one machine (roadmap item 5): implemented in `persistence.coordination`
and `persistence.file_coordinator`; multi-host (PostgreSQL) deferred.
