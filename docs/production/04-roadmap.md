# 04 — Prioritized roadmap for steps 3 to 14

Status: **Proposed**, for the owner's decision. Sizes are estimates, not measurements:
**S** ≈ up to 1 day of focused work, **M** ≈ 2 to 5 days, **L** ≈ more than a week.
"Trigger" is the measurement or requirement that would justify starting a deferred
item. Finding and limit numbers (L1…L11) refer to
[01-reconnaissance.md](01-reconnaissance.md); threat numbers (T3, D2…) to
[02-threat-model.md](02-threat-model.md).

## Recommended order

The brief's own order (versioning → strict profile → conformance suite → PostgreSQL
coordinator → effects → PII → encryption/anchoring → backpressure → fault tests →
observability → supply chain/docs) is kept, with two changes argued below: the
coordinator **contract** (fencing, versions) is done on the existing single-host stores
before any PostgreSQL work, and PostgreSQL / KMS / WORM adapters are deferred until a
deployment needs them.

| Prio | Step | What, concretely | Size | Depends on | Risk | Now or defer | Trigger / measure of success |
|---|---|---|---|---|---|---|---|
| 0 | (housekeeping) | Pin `mypy` and `ruff` versions in `[dev]` so CI is reproducible (L10); fix `SECURITY.md` supported versions (L11) | S | — | Low | **Now** (needs owner OK: touches packaging metadata) | `mypy` = 0 errors with the pinned version |
| 1 | 5 — Format versioning | Envelope (`format`, `format_version`, `writer`, `config_hash`, `migrated_from`) for checkpoints, receipts, audit events, head; read N−1 (0.8.1) fixtures; refuse unknown future versions; add checkpoint **generation** | M | — | Medium (compatibility) | **Now** | Fixtures written by 0.8.1 resume under the new version; future format refused with a clear error; checkpoint freshness covered by tests |
| 2 | Checkpoint freshness hardening (part of 5 and 8) | `run_finished` terminal in `verify_audit`; resume refuses a checkpoint older than the known generation | S | 1 | Medium (audit semantics) | **Now** | Freshness tests pass at resume and at `audit-verify` |
| 3 | 6 — `production-strict` profile | One profile that refuses at startup: unsigned audit, `approve_all`, no output guard, remote executor without timeout, unbounded sizes or concurrency, unpinned models, memory store, resume without durable store, uncalibrated routing when required, PII destination without policy; same checks in `doctor` | M | 1 (for store capabilities) | Low | **Now** | One test per refusal with an actionable message; existing users unaffected (opt-in) |
| 4 | 11 — Adapter conformance suite | Reusable pytest suite for `CheckpointStore`, coordinators, `ReceiptStore`/`EffectStore`, audit sinks, routers, detectors, executors, review policies; run against every built-in adapter | M | 1 | Low | **Now** | All built-in adapters pass; a deliberately broken adapter fails the right tests |
| 5 | 3a — Coordinator contract on one host | `RunCoordinator` protocol with leases, fencing tokens, versions/CAS; `Memory` and `File` implementations (file = one host, stated as such); stale-writer tests (old worker loses its lease, writes, is refused) | M | 1, 4 | Medium | **Now** | Probe P4 of 01 refused; brief's six coordinator tests pass on the file implementation (single host) |
| 6 | 4 — Effects lifecycle | `EffectStore` with atomic `begin_if_absent`, `UNKNOWN`/`RECONCILING`/`NEEDS_HUMAN`, `Reconciler` with integrator callback, retention coordinated with checkpoints; DB-API outbox reference; crash tests at the six points listed by the brief | L | 1, 4, 5 | Medium-High (semantics) | **Now** (highest business value) | Crash matrix: no effect forgotten, none replayed blindly, in all six crash points |
| 7 | 7 — PII in depth (core) | `Sensitive[T]` classification, destination policies, configurable detector-failure policy, canary tests across every storage and log location | M-L | 3 | Medium | **Now** (core); pseudonymization vault **deferred** | Canary values never found in forbidden locations, with all detectors disabled for classified fields |
| 8 | 9 — Bounds | `max_active_runs`, bounded worker queue, bound on abandoned threads (L6), run-level deadlines, per-workflow and global budgets; `Retry-After` surfaced in failure classification | M | 5 | Low | **Now** (small part), rest with 3b | Memory and thread count stay bounded in a short overload test (measured) |
| 9 | 10 — Fault and property tests | Hypothesis: bounded random nets, engine vs reference model, executed path ∈ proven paths; fault injection for `ENOSPC`, `fsync` errors, corrupted files; fuzzing of YAML/JSON/codec/canonicalization | M-L | 1, 5, 6 | Low | **Now, incrementally** (with each step) | Each bug found becomes a regression test; durations kept reasonable (no full mutation run) |
| 10 | 12 — Observability and benchmarks | New metrics (orphans, fencing refusals, unknown effects and age, anchoring errors, saturation); before/after benchmark (throughput, p50/p95/p99, memory, resume time); short chaos run; commands for 24–72 h runs **without** claiming they were run | M | 5, 6 | Low | After 5 and 6 | Only measured numbers published; targets labelled as targets |
| 11 | 8 — Audit anchoring (local) | `AnchorSink` to a local append-only directory: dated, never overwritten, chained exports; verification against the last anchor; documented rollback window | M | 2 | Low | **Now-ish** (after 2) | Joint rollback of file + head detected when an anchor exists |
| 12 | 13 — Supply chain (local) | Local SBOM (CycloneDX), reproducible build check (two builds, same hashes), wheel/sdist tests in a clean venv, hash-pinned dev requirements; signing prepared but **not executed** (Sigstore needs an online identity; only at release time with the owner) | S-M | — | Low | Before the next release | Two local builds give identical hashes, SBOM generated; nothing uploaded |
| 13 | 14 — Docs and compatibility | Guarantees/assumptions/limits pages, migration guide, ADR index, examples; never document an unimplemented feature | M (continuous) | all | Low | Continuous | Doc tests green; every guarantee points to a test |
| D1 | 3b — **PostgreSQL coordinator** | `PostgresRunCoordinator` (`[postgres]` extra, psycopg 3), migrations, one transaction for state + audit + effects + outbox, `SKIP LOCKED` worker loop, tests against a real local PostgreSQL | L | 4, 5, 6 | High (new backend, distributed semantics, test infrastructure) | **Defer** | A real deployment needs more than one host, or measured single-host throughput (≈ 180–220 run/s with synced files on the measured box, 01 §6) is not enough, or an availability requirement rules out a single host. Before that, an optional SQLite coordinator (one host, standard library) can be measured first |
| D2 | 8 — **KMS / vault adapters**, envelope encryption | `KeyProvider` interface now (S, env provider); envelope encryption of checkpoints/receipts as `[crypto]` extra (M); cloud KMS / vault adapters (L) | S / M / L | 1 | Medium | Interface **now**; encryption after 7; KMS **defer** | A user stores personal data at rest under a compliance requirement, or names a KMS to support |
| D3 | 8 — WORM object storage anchoring | S3 Object Lock / equivalent adapter | M | 11 | Medium | **Defer** | A user needs off-host immutable anchors; local anchoring exists first |
| D4 | 7 — Pseudonymization vault | Reversible tokens for personal data with a separate key | L | 7, D2 | Medium | **Defer** | A workflow must send pseudonymized data to a provider and re-identify the answer |
| D5 | 9 — asyncio executor path | Only if measured | L | 8, 10 | High | **Defer** | A benchmark where threads are the measured limit (ADR 0002) |
| D6 | 10.5 — TLA+ spec of leases/fencing | Small spec, model-checked with TLC | M | 5 | Low | After 5, **only if TLC is available locally**; never claimed verified without a TLC run | TLC run log with the explored state count |

## Recommendation for the next phase

Start with priorities 0 to 5 (housekeeping, format versioning with checkpoint freshness hardening, strict
profile, conformance suite, coordinator contract on one host). They are local, keep the
public API, close the two concrete findings of the reconnaissance (checkpoint freshness,
P4 stale write) and prepare every later adapter. Then priority 6 (effects lifecycle),
which carries the most business value. Defer PostgreSQL, KMS, WORM and asyncio until a
measurement or a named deployment justifies them; this is consistent with the project's
maturity (0.8.1, Beta, single maintainer) and avoids shipping heavy adapters nobody runs.

Every phase ends with the full suite, ruff, format, mypy and coverage ≥ 97 %, one local
commit per coherent change, and nothing pushed, tagged or published without the owner's
explicit approval.
