# Architecture decision records

Each record states one significant decision: its context, the decision, its
consequences and its status. Format: `NNNN-title.md` with the sections Context,
Decision, Consequences, Status. A record is never rewritten once **Accepted**; a later
record supersedes it.

| # | Title | Status |
|---|---|---|
| [0001](0001-record-architecture-decisions.md) | Record architecture decisions | Accepted |
| [0002](0002-keep-synchronous-threaded-execution.md) | Keep synchronous, threaded execution; no asyncio rewrite or microservices without measurement | Proposed |
| [0003](0003-run-coordinator-leases-fencing-versions.md) | Run coordinator contract with leases, fencing tokens and versioned state | Accepted (one machine) |
| [0004](0004-external-effect-lifecycle.md) | External effects as a native lifecycle with an UNKNOWN state and reconciliation | Accepted (implemented in 0.9.0) |
| [0005](0005-versioned-durable-formats.md) | Explicit versioning and migrations of durable formats | Accepted (implemented in 0.9.0) |
| [0006](0006-production-strict-profile.md) | A single opt-in `production-strict` profile | Accepted (implemented in 0.9.0) |
| [0007](0007-optional-heavy-adapters.md) | PostgreSQL, KMS and WORM as optional, deferred adapters behind light interfaces | Proposed |
| [0008](0008-pii-defense-in-depth.md) | Data protection that does not depend on detection alone | Proposed |
| [0009](0009-checkpoint-freshness-and-terminal-runs.md) | Checkpoint freshness and terminal `run_finished` | Accepted (implemented in 0.9.0) |
