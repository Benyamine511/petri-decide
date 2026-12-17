# 02 — Fault model and threat model

Status: working document (step 1 of the production-hardening plan), based on the code of
0.8.1 (`e68f49d`) and on the reconnaissance in [01-reconnaissance.md](01-reconnaissance.md).
"Current mitigation" describes code that exists today; "Step" names the step of the plan
(see [04-roadmap.md](04-roadmap.md)) that is expected to address the residual risk. No
mitigation listed as future is implemented yet.

## 1. Assets

| Asset | Why it matters | Where it lives today |
|---|---|---|
| User content (request text, `data`, outputs) | May contain personal data or secrets | Memory; checkpoints and receipts in clear (`0600`) until the run finishes |
| Routing decisions and their proof | The reason a workflow is trusted | Net + verifier in memory; decisions in checkpoints and audit |
| Audit trail | Evidence of what happened, for compliance and incident response | JSONL file + `.head`, or SQL table, or OTel |
| Audit key (`PETRI_AUDIT_KEY`) | Authenticates audit and checkpoints | Environment variable; never written (subkeys only) |
| Provider API keys | Spend and data access at the LLM provider | Environment variable, wrapped in `Secret` |
| External effects (payments, messages, writes) | Must not be lost or duplicated silently | Receipts (`FileReceiptStore` or custom) |
| Run state (marking, budgets used) | Correct resumption | Checkpoints |
| Models and dependencies | Decide routing and PII flags | Hugging Face cache / local files; PyPI packages |

## 2. Trust boundaries

1. **User input → framework**: request text and `data` are untrusted (prompt injection,
   oversized or malformed values, obfuscated PII).
2. **Framework → executor**: executors are code supplied by the integrator; built-in
   LLM executors send content to a **provider outside the trust boundary**.
3. **Provider → framework**: responses are untrusted (size, schema, injected
   instructions, PII echoed back).
4. **Framework ↔ storage**: checkpoints, receipts and audit are on a disk or database
   that other principals may be able to write (operators, backups, other services).
5. **Framework ↔ model supply chain**: routers and detectors load weights and code from
   package indexes and model hubs.
6. **Process ↔ process / host ↔ host**: several workers may claim the same run.

## 3. Attackers and failure sources considered

- **A1 External user** who controls request text (prompt injection, PII smuggling,
  resource exhaustion).
- **A2 Malicious or compromised provider / network on the path** (responses, latency,
  replay of responses).
- **A3 Integrator mistake or malicious custom executor** (uncounted calls, ignored
  budgets, data exfiltration).
- **A4 Insider or compromised service with write access to storage** (audit, checkpoint
  or receipt tampering, rollback).
- **A5 Supply-chain attacker** (malicious package or model upload).
- **A6 Key thief** (audit key or provider key leaked).
- Non-malicious faults: crashes, power loss, full disk, slow or dead dependencies.

## 4. Fault model (brief, step 1 item 4)

| Fault | Current behavior in code | Residual risk | Step |
|---|---|---|---|
| Worker crash (exception) | Exceptions outside the net propagate; claim released by `CheckpointManager.claim` context; state is the last checkpoint | The step in progress is replayed on resume (at-least-once) | 4 |
| `SIGKILL` / abrupt stop | OS releases the file lock (tested: `test_run_claims.py`); checkpoint writes are atomic | Same as above; an executor without `Idempotent` may repeat its effect | 4 |
| Disk full | `FileCheckpointStore.save` / `FileReceiptStore._write` raise and remove the temp file; audit sink raises → run stops (fail-closed) | Untested (no `ENOSPC` injection found); the effect may already have happened when the receipt write fails → receipt stays `in_flight` → `OutcomeUnknown` on resume (safe direction) | 10 |
| `fsync` failure | Propagates (`os.fsync` not wrapped); no retry of fsync (correct: a retried fsync can falsely succeed) | Untested; behavior after a failed fsync on the *audit* file (later lines may follow a lost one) not specified | 10 |
| Database unavailable | Only `DbApiAuditSink`: error re-raised in the caller, connection reopened next time; run stops | No coordinator DB yet | 3 |
| Network partition | Single-host lock only; a lock on a network file system can be lost while the old process keeps running | Two workers may run the same `run_id` (documented); no fencing (L2) | 3 |
| Lease expired | No leases exist | — | 3 |
| Old worker still active | Not detected; `save` does not check the claim (probe P4) | Stale overwrite of newer state | 3 |
| Slow / unavailable provider | Total deadline (default 60 s) on built-in executors; failure → `on_failure` of the net | Abandoned worker threads (L6); `timeout=None` allowed; custom executors unbounded (L7) | 6, 9 |
| Effect done but result lost | `Idempotent`: receipt `in_flight` → `OutcomeUnknown`, never replayed by default | No reconciler, no `UNKNOWN` queue, no age metrics (L4) | 4, 12 |
| PII detector unavailable | ML detector load errors surface at construction (`doctor` checks); runtime errors: egress guard blocks, gate routes to fallback, malformed text raises all flags | Failure policy is not configurable per destination; no classification layer independent of detectors (L9) | 7 |
| Corrupted checkpoint | Unreadable → `CheckpointError`; altered → MAC mismatch → refused (keyed); unkeyed: plain SHA-256 + warning | Checkpoint freshness not checked (L1; hardened, see 05 §3) | 5, 8 |
| Corrupted audit | `verify_audit` detects modification, reorder, deletion inside a run, signature errors, downgrade (with key), tail truncation (with head) | Head deletion → warning only (L8); joint rollback of file + head undetectable; `run_finished` not terminal (hardened, see 05 §3) | 8 |

## 5. Threats (STRIDE-oriented)

Severity is a qualitative estimate (High / Medium / Low) for a deployment that follows
`docs/production.md`; it is not a measured probability.

### 5.1 Information disclosure

| # | Threat | Current mitigation in code | Residual risk | Sev. | Step |
|---|---|---|---|---|---|
| I1 | **PII leakage to an LLM provider** through any path (fallback, error feedback, hooks, `data`, outputs) | Egress guard on every non-local executor, content serialized in full, fail-closed on errors and size; decision-gate constraints; rules always on, ML detectors additive | Detectors miss what they do not recognize (names without ML detector, free-form identifiers); no explicit classification (`Sensitive[T]`); opt-out per executor exists | High | 7 |
| I2 | PII at rest in checkpoints / receipts | `0600` files in `0700` folders; redaction of finished runs (default) | Clear text while a run is unfinished or interrupted; backups copy it; no encryption | Medium | 8 |
| I3 | PII in audit / logs / errors | Content-free events; HMAC fingerprints with key, none without; logs name types not content | Free-text error messages from executors are fingerprinted, not stored; custom sinks may log more | Low | 8, 11 |
| I4 | PII echoed by the model in outputs | Output guard (`block`/`redact`/`review`), `output_schema` | Only active when configured | Medium | 6 |
| I5 | Provider key disclosure | `Secret`, env var names only, redaction in errors | Process memory; custom executors | Low | 6 |

### 5.2 Tampering

| # | Threat | Current mitigation | Residual risk | Sev. | Step |
|---|---|---|---|---|---|
| T1 | Audit modification, reordering, deletion inside a run | HMAC chain per run, `verify_audit` | Requires key at verification time to detect downgrade | Low | — |
| T2 | **Audit rollback / tail truncation** | `.head` file per instance; instance counters | Head deletable (warning only); joint rollback undetectable; no automated external anchoring | Medium | 8 |
| T3 | **Checkpoint freshness** | MAC binds content to key, not to freshness | Freshness not checked before the hardening (L1; see 05 §3) | Medium | 5, 8 |
| T4 | Receipt forgery (fake `done` with chosen output) | File permissions | Receipts unsigned (documented); forged output returned without calling the executor (output guard still applies if configured) | Medium | 4, 8 |
| T5 | Configuration change between start and resume | `config_hash` checked; `force_config` needed | Explicit override exists by design | Low | — |
| T6 | **Prompt injection** changing routing or policy | Routers are classifiers (no instruction following); constraints are deterministic rules applied after scoring; guards do not read instructions from content | A classifier can still be pushed toward another *allowed* label; conformal set and fallback limit the damage; an LLM executor itself remains injectable (its outputs are guarded, its tools are the integrator's) | Medium | 7, 10 |

### 5.3 Repudiation / spoofing

| # | Threat | Current mitigation | Residual risk | Sev. | Step |
|---|---|---|---|---|---|
| R1 | Denying that a run happened (whole run removed) | Instance counter gap detection, head | Whole-instance removal with its head entry, if the attacker controls the head | Medium | 8 |
| S1 | A second worker impersonating the owner of a run | OS lock | No identity/fencing token in writes (L2) | Medium (multi-host) | 3 |
| S2 | **Stolen audit key** → forged audit and checkpoints | Key never written; key id; strength estimate refuses weak keys | No KMS, no revocation list, no per-environment separation enforced; rotation is manual (`keys=` at verification) | High if stolen | 8 |

### 5.4 Denial of service / resource exhaustion

| # | Threat | Current mitigation | Residual risk | Sev. | Step |
|---|---|---|---|---|---|
| D1 | Huge or deeply nested input | `max_chars` per point, `EGRESS_MAX_CHARS` fail-closed, nesting depth checks (`check_data`, `NestedTooDeep`), response size cap | No global admission limit on concurrent runs across callers | Medium | 9 |
| D2 | **Budget overrun through internal retries** | No hidden retries in built-in executors; SDK `max_retries=0`; wire-request cap for Pydantic AI; all calls counted even on failure | Custom executors cooperative (L7); providers that ignore `max_retries` | Medium | 9, 11 |
| D3 | Thread / memory growth under slow providers | One pool per orchestrator; `run_many` bounded window; `MetricsSink(max_in_flight=10_000)` | Abandoned threads after deadlines (L6); no global queue bound | Medium | 9 |
| D4 | Disk exhaustion (checkpoints, receipts, audit) | Retention for finished checkpoints | Receipts never purged; audit rotation left to the operator | Medium | 4, 9 |
| D5 | State-space explosion in `verify` | `DEFAULT_STATE_LIMIT = 200_000`, reported | By design | Low | — |

### 5.5 Elevation of privilege / supply chain

| # | Threat | Current mitigation | Residual risk | Sev. | Step |
|---|---|---|---|---|---|
| E1 | **Malicious or incorrect custom executor** | `TaskView` is a frozen copy; egress guard runs before it; outputs checked (`_check_output`, output guard) | An executor is arbitrary Python in-process: it can do anything the process can (by nature of a library) | High (inherent) | 6 (document), 11 |
| E2 | **Compromised dependency** | CI `pip-audit` on four extras sets; core depends only on PyYAML; hashed tool installs in CI | Users' installs are not hash-pinned; no SBOM | Medium | 13 |
| E3 | **Compromised / moved ML model** | Revision pinning by commit, `sha256=` file checks, strict mode env var | Strict mode is opt-in | Medium | 6, 13 |
| E4 | Code import through configuration | Only declared modules imported (`_importing.py`, `test_import_isolation.py`); checkpoints never import code (allow-listed models) | — | Low | — |

## 6. What this model does not cover

- The quality of model answers and the real-world accuracy of routing: measured on data,
  never proven.
- Attacks on the host OS, the Python interpreter or the provider's infrastructure.
- Exactly-once execution of external effects: impossible without the external system's
  cooperation (idempotency key or outbox); the plan never claims it.
- Detection of 100 % of personal data in free text: not achievable; the plan adds layers
  that do not depend on detection (classification, destination policies) instead.
