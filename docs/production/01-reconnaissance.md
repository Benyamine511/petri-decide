# 01 — Reconnaissance: current state of petri-decide 0.8.1

Status: working document of the production-hardening effort (step 1 of the plan).
Scope: the code at `origin/main` = `e68f49d` (merge of `release/0.8.1`), read on
2026-12-16. Every claim below points to a module; every number was measured on that date
(commands in [Baseline](#6-baseline-measured)). Nothing here is a promise about future
versions.

petri-decide is a framework for **verifiable agent orchestration**: a workflow is a Petri
net that is formally explored before execution; routing is done by a local,
non-generative decision model with conformal calibration; budgets and call limits are
part of the proof; PII and egress guards, an output guard, a chained HMAC-signed audit,
checkpoints with crash recovery and idempotency receipts for external effects complete
it. This document inventories what the **code** guarantees today, under which
conditions, and where it stops.

## 1. Component map

| Layer | Modules | Role |
|---|---|---|
| Configuration | `config/loader.py`, `config/net.py`, `config/points.py`, `config/guard.py`, `config/reading.py` | YAML/JSON loading (duplicate keys refused), strict schema, configuration fingerprint (`config_hash`) |
| Petri model | `net/model.py` | Immutable `Net`: places, typed transitions (`Kind`), `BudgetPair`, `DecisionSite`, dense markings |
| Step semantics | `net/engine.py` | Pure functions `next_step`, `consume`, `produce`, `route_options`, store-conflict detection; **shared by the engine and the verifier** |
| Verifier | `verify/explorer.py`, `verify/report.py` | Exhaustive exploration using the same engine functions; checks budgets, reachability of final/success states, bounds, batch store conflicts; state limit `DEFAULT_STATE_LIMIT = 200_000` |
| Orchestrator | `orchestrator.py` | Entry point: `run`, `run_many`, `resume`, `decide`, `purge`; main loop `_loop` (one checkpoint after each step) |
| Run internals | `_run/assembly.py`, `_run/batch.py`, `_run/checkpoints.py`, `_run/emitter.py`, `_run/state.py` | Component assembly; batch execution with per-transition call budgets; checkpoint save/verify/restore and claims; audit emission (fail-closed) |
| Decision model | `routing/gate.py`, `routing/keyword.py`, `routing/gliner.py`, `routing/strands_decider.py`, `routing/conformal.py`, `routing/calibration.py`, `routing/adjust.py`, `routing/evaluation.py` | Router contract, constraints (flag → forbidden labels → redirect), split-conformal prediction sets, calibration and evaluation; routers are classifiers, never generative judges |
| Detectors | `routing/detectors.py` (`pii` rules + checksums), `routing/_pii_text.py`, `routing/_pii_numbers.py`, `routing/_secrets.py` (`secret`), `routing/token_pii.py` (`token-pii`), `routing/entities.py` (`gliner-entities`) | Text → bool flags; rules always run, ML detectors are additive (OR) |
| Guards | `execution/egress.py` (`EgressGuard`), `execution/output_guard.py` (`OutputGuard`) | Egress: last check before content leaves for any executor not declared local; output: checks what executors return before it is stored |
| Executors | `execution/openai_compat.py`, `execution/pydantic_ai.py`, `execution/_wire_budget.py`, `execution/builtin.py`, `execution/factory.py`, `execution/settings.py`, `execution/secrets.py` | Built-in LLM executors (no hidden retries, total deadline, response size cap, wire-request cap), `Secret` wrapper |
| Effects | `execution/idempotency.py` | `Idempotent` wrapper, `ReceiptStore` protocol, `MemoryReceiptStore`, `FileReceiptStore` |
| Task state | `execution/task.py` | `Task` (mutable, engine only), `TaskView` (frozen copy for executors), `CallCounter` |
| Persistence | `persistence/store.py`, `persistence/codec.py` | `CheckpointStore`/`SupportsClaims`/`SupportsPurge` protocols, `MemoryCheckpointStore`, `FileCheckpointStore` (atomic + fsync, OS file lock), typed reversible codec with allow-listed models |
| Audit | `audit/events.py`, `audit/chain.py`, `audit/hashing.py`, `audit/sinks.py`, `audit/_key_strength.py`, `audit/metrics.py`, `audit/otel.py` | Content-free events, per-run hash chain, HMAC-SHA256 with key id, `verify_audit`, JSONL sink with head file, DB-API sink, metrics and OpenTelemetry sinks |
| Human review | `human/policies.py` | `ApproveAll`, `RejectAll`, `RejectIfMatches`, `Interactive` |
| Tooling | `cli.py`, `doctor.py`, `scaffold.py` | CLI, offline diagnosis, project scaffolding |

## 2. Guarantees that exist in code, and their conditions

| Guarantee | Where | Conditions / limits found in code |
|---|---|---|
| What is proven is what is executed | `net/engine.py` used by both `orchestrator._loop` and `verify/explorer._Explorer` | Holds for the net semantics. Executors, hooks and routers are opaque: the proof enumerates their possible outcomes, not their behavior |
| Run refuses to start if the proof fails | `Orchestrator(require_verified=True)` (default) | Can be disabled by the caller; `_loop` still bounds `max_fires` at run time |
| Call budgets | `_run/batch.py` `_allocate_calls`, `execution/task.py` `CallCounter.charge/record`, `commit` (post-check against `net.max_calls`) | Built-in executors charge **before** each request. Custom executors are **cooperative**: a call made without `task.charge()`/`task.record()` is not counted (documented in `docs/production.md`, Known limits) |
| No hidden SDK retries in built-in executors | `execution/openai_compat.py` (one request per execution), `execution/pydantic_ai.py` (`retries=0`, `max_retries=0` sent, explicit non-zero refused), `_wire_budget.py` | Providers that ignore `max_retries` keep their own retries (warning `UnsupportedSettingWarning`) |
| Total deadline on built-in executors | `openai_compat._send` (worker thread + `join(timeout)`), `pydantic_ai` (`asyncio.wait_for`) | `timeout=None` is accepted (no deadline). On deadline the OpenAI-compatible worker thread is **abandoned, not stopped** (daemon thread; response closed if already opened): the provider may still process the request |
| Decision gate is fail-safe | `routing/gate.py` (contract, constraints, conformal set), `orchestrator._decide_step` | A router or detector exception routes to the point's **fallback** (reason `router_error`); a malformed input with failing detectors raises every flag (`_flags_fail_closed`) |
| Egress guard on every non-local executor | `execution/egress.py` `EgressGuard.__call__`, `_run/batch._execute` | Fail-closed on detector error and above `EGRESS_MAX_CHARS`; uninspectable objects block. Opt-out per executor (`egress_guard: false`) is reported by `verify`. Protection is **detector-based only**: there is no explicit data classification (a value the detectors miss is sent) |
| Output guard | `execution/output_guard.py` | Active only when the workflow declares `output_guard`, `output_policy` or `output_schema` (`_run/assembly.build_output_guard` returns `None` otherwise) |
| Content-free audit | `audit/events.py`, `audit/hashing.py` | Only names, scores, reasons and fingerprints; without key, no content fingerprint is written (`UNKEYED`) |
| Audit integrity | `audit/chain.py` `AuditHasher`, `verify_audit` | HMAC only with a key; key rotation via `key_id` + `keys=`; downgrade to `sha256:` detected **when the verifier has a key**; tail truncation detected **only if the `.head` file is present** (warning otherwise); a joint rollback of file + head is undetectable (documented) |
| Audit is fail-closed | `_run/emitter.AuditEmitter.emit` | A sink exception propagates and stops the run |
| Checkpoint durability | `persistence/store.FileCheckpointStore.save` | temp file + `fsync` + `os.replace` + directory `fsync`; an `fsync` error propagates (no retry, temp file removed) |
| Checkpoint integrity | `_run/checkpoints.CheckpointManager._check_integrity` | HMAC with audit key; plain SHA-256 without key (warning `CheckpointIntegrityWarning`); format `checkpoint@1` refused when keyed. **No freshness check** at the time of the reconnaissance (see §3, L1; hardened since) |
| One active run per `run_id` | `CheckpointManager.claim` + `FileCheckpointStore.claim` (`flock` / `msvcrt.locking`) | Per host or on a file system with reliable locks; documented as **not** a distributed lock. No lease, no expiry, no fencing token |
| Resume semantics | `Orchestrator._resume` | At-least-once: the interrupted step is replayed; `seq` numbers reserved per checkpoint (`seq_block = 5 × transitions + 4`) so replayed events never reuse a number |
| External effects | `execution/idempotency.Idempotent` | Receipt `in_flight` before the call, `done` after; an `in_flight` receipt raises `OutcomeUnknown` (no blind replay) unless `on_unknown="retry"`. Receipts are unsigned and never purged (documented in `docs/idempotency.md`) |
| Data minimisation at rest | `CheckpointManager.save` (`redacted` once finished, unless `keep_finished_data`), `0o600`/`0o700` permissions | Text, `data` and outputs of **unfinished** runs are stored in clear in checkpoints and receipts |
| Supply chain | `routing/gliner.py` `is_pinned_revision`, `PETRI_DECIDE_STRICT_SUPPLY_CHAIN`, `token_pii` `sha256=`, CI actions pinned by commit, hashed build/audit tool requirements | Strict mode is opt-in via environment variable |

## 3. Limits observed in the code (with evidence)

Probes were run with a synthetic random key and synthetic text, in a temporary folder
that was deleted afterwards (script kept outside the repository, see §6).

- **L1 — Checkpoint freshness.** A validly signed checkpoint was not bound to the latest
  state of its run (hardened since, see [05 §3](05-durable-formats.md)); details only
  through the private channel of `SECURITY.md`, never a public issue.
- **L2 — No fencing.** `FileCheckpointStore.save` does not check that the caller holds
  the claim: a second store object on the same folder wrote a checkpoint while another
  held the lock (probe P4: accepted). Within one host the orchestrator always claims
  first, so this matters only for custom code or for multi-host deployments where a lock
  is lost (network partition, unreliable NFS/SMB lock). There is no lease, expiry,
  version or compare-and-swap in the `CheckpointStore` protocol.
- **L3 — Receipt begin is not atomic.** `Idempotent.__call__` does `store.get(key)`
  then `store.begin(key)`; `ReceiptStore` has no "begin if absent" operation. Safe
  under the run claim; not safe if two workers execute the same run (L2).
- **L4 — No effect lifecycle beyond `in_flight`/`done`.** No `UNKNOWN` →
  `RECONCILING` state, no reconciler, no human-review queue for unknown effects, no
  metrics on their age; `OutcomeUnknown` makes the transition fail and the net decides.
  The transactional outbox is documented as a pattern (`docs/idempotency.md`) but not
  implemented.
- **L5 — Durable formats are versioned by name only.** `checkpoint@2` (and `@1` read
  with conditions), `receipt@1`, `audit-head@1`; no writer version check on read
  except `petri_decide` stored in the checkpoint, no explicit migration functions, no
  compatibility fixtures directory for each format.
- **L6 — Abandoned threads on deadline.** `openai_compat._send` leaves the worker
  thread running after the deadline; repeated timeouts against a slow provider grow the
  number of live threads with no bound in the framework (measurement not run yet; step 9).
- **L7 — Custom executors have no deadline and cooperative budgets.** Function executors
  run without timeout (`_run/batch._execute` calls `executor(view)` directly) and their
  model calls are counted only if they call `charge`/`record`.
- **L8 — Audit head optional.** Deleting `FILE.head` turns tail-truncation detection
  into a warning (probe P1: last run removed, head deleted → `ok=True`, one warning
  "no head checked"). `_advance_head` renames the head without a directory `fsync`.
  The DB-API sink has no head at all.
- **L9 — Detector failure policy is fixed.** Detector errors are fail-closed (egress,
  malformed input) or route to the fallback (decision gate). There is no configurable
  per-destination failure policy and no explicit sensitivity classification.
- **L10 — Static analysis drift.** `mypy` (unpinned, `>=1.10` in `[dev]`) resolved to
  2.5.0 and reports 2 errors in `execution/openai_compat.py` (lines 180 and 185,
  `no-any-return` on the alias properties `system` and `output_model`). The code did
  not change; the checker did. CI uses the same unpinned range, so the `quality` job
  would fail on a fresh install today (not verified on GitHub: nothing was pushed).
- **L11 — Stale policy text.** `SECURITY.md` says fixes go to "the 0.5 series"; the
  latest release is 0.8.1.

## 4. Tests, CI and benchmarks found

- 175 entries in `tests/` (test modules plus helpers and data); property-based tests
  with Hypothesis exist for the decision gate and conformal prediction
  (`test_prop_gate.py`, `test_prop_conformal.py`, `test_conformal_safety.py`), not
  for the Petri engine against a reference model.
- Real process deaths are tested: `SIGKILL` of a lock holder (`test_run_claims.py`),
  `os._exit` in the middle of a step (`test_persistence_hardening.py`,
  `test_run_claims.py`) and around receipts (`test_idempotency.py`). `fsync` calls are
  checked with a spy (`test_durability.py`). Disk-full (`ENOSPC`) and `fsync`
  failure injection were **not found**.
- CI (`.github/workflows/ci.yml`): ruff + format + mypy on 3.11/3.13; tests on
  Ubuntu/Windows/macOS × 3.11/3.12/3.13 with coverage enforced at 97 % on Linux and 95 %
  without `[onnx]`; `pip-audit` on four resolved extras sets; build, `twine check`,
  wheel smoke test. Actions pinned by commit; tools installed with `--require-hashes`.
  `publish.yml` publishes on `v*` tags with Trusted Publishing (out of scope here:
  nothing is tagged or published in this effort).
- Benchmarks: `benchmarks/load.py` (orchestration cost with simulated executors). This
  phase adds `benchmarks/persistence_costs.py` (cost of checkpoints and audit fsync
  policies on the local disk).

## 5. Gaps against the brief (summary)

| Brief item | Today |
|---|---|
| Durable run coordinator with leases, renewal, fencing | Not present (OS file lock, single host) |
| Versioned state + compare-and-swap | Not present |
| Effect lifecycle with `UNKNOWN`/reconciliation, outbox | Partial (`in_flight`/`done`, `OutcomeUnknown`); outbox documented only |
| Explicit format versions, migrations, N−1 reading | Partial (format names, `@1` read path for checkpoints) |
| Single `production-strict` profile | Partial (`require_audit_key`, `require_verified`, `PETRI_DECIDE_STRICT_SUPPLY_CHAIN`, `--allow-approve-all` gating in the CLI); no single profile |
| PII classification independent of detectors | Not present (detectors only) |
| Encryption at rest, KMS adapter, crypto-shredding | Not present (file permissions only) |
| Automated audit anchoring to WORM | Not present (head file, manual copy advised) |
| Bounded queues, run admission, retry storms, `Retry-After` | Partial (bounded `run_many` window, one pool per orchestrator); no global admission control, no retry machinery by design (retries go through the net) |
| Engine vs reference model property tests, fuzzing, crash matrix | Partial (see §4) |
| Adapter conformance suite | Not present |
| SBOM, signatures, reproducible build check | Partial (provenance attestation in `publish.yml`; no local SBOM) |

## 6. Baseline (measured)

Environment: box Linux 6.12 x86_64, 8 vCPU (Intel Xeon), ext4 on `/workspace`,
Python 3.12.14 in a fresh `uv` venv, package installed as CI does for its Linux test
job.

```bash
cd /workspace/petri-prod
uv venv --python 3.12 .venv && . .venv/bin/activate
uv pip install -e ".[dev,onnx]"          # petri_decide 0.8.1
python -m pytest -p no:cacheprovider --durations=10 --cov=petri_decide \
  --cov-report=term-missing:skip-covered --cov-fail-under=97
ruff check . && ruff format --check .
mypy
```

| Check | Result |
|---|---|
| pytest | **2637 passed, 0 failed, 3 skipped**, 256 warnings, 205.64 s (wall clock 3 min 27 s) |
| Skipped | `test_real_llm.py` (needs `PETRI_REAL_LLM=1` and a real key: not run, by rule), `test_token_pii_real.py` ×2 (needs the 1556-text study corpus) |
| Coverage (branch) | **98.02 %** (8319 statements, 121 missed; 2588 branches, 91 partial); threshold 97 % met |
| ruff 0.17.7 | `All checks passed!`; format: 287 files already formatted |
| mypy 2.5.0 (strict) | **2 errors** in 1 file (L10) |
| Slowest test | `test_audit_081_pydantic_ai_retries.py::test_explicit_zero_is_accepted_and_sends_one_request` 13.37 s |

Measured durability cost (`python benchmarks/persistence_costs.py --runs 200 --dir
/workspace/petri-prod-baseline`, reference workflow, no model, synthetic text):

| Scenario | Concurrency | Throughput | p50 | p95 | p99 | Checkpoint writes / run |
|---|---|---|---|---|---|---|
| memory audit, no checkpoints | 1 | 1739.7 run/s | 0.56 ms | 0.63 ms | 0.85 ms | 0 |
| file checkpoints, memory audit | 1 | 221.0 run/s | 4.21 ms | 5.67 ms | 6.00 ms | 6 |
| file checkpoints + JSONL audit `fsync=per_event` | 1 | 180.0 run/s | 5.40 ms | 6.12 ms | 6.73 ms | 6 |
| file checkpoints + JSONL audit `fsync=per_run` | 1 | 201.1 run/s | 4.78 ms | 6.21 ms | 6.97 ms | 6 |
| file checkpoints + JSONL audit `fsync=per_event` | 8 | 206.4 run/s | — | — | — | 6 |

Reading: on this disk, durability (six synced checkpoint writes per run of this
three-step workflow) costs about 3.6 ms per run, about 6.5 times the orchestration itself;
running 8 runs concurrently raised throughput by only about 15 % (180 → 206 run/s), so
the limit is the synced writes, not the Python CPU. This is one machine, one workflow:
it is evidence for the architecture choices in `03-target-architecture.md`, not a
general figure.

`python benchmarks/load.py --runs 200` reproduced the published orders of magnitude on
this box: 718.3 run/s at concurrency 1 without delay (p50 1.2 ms), 134.6 run/s at
concurrency 8 with 20 ms executors (p50 61.9 ms), 234.1 run/s at concurrency 32 (every
parallel execution waited for a pool worker, 25 045 ms of total wait).

Not run in this phase: real LLM tests, the token-pii corpus test, mutation testing,
long endurance runs, multi-host tests.
