# Going to production

A checklist, then the details of each item. `petri-decide doctor workflow.yaml`
automatically checks those that can be checked without a network.

| Item | To do |
|---|---|
| API keys | `api_key_env: NAME` in the workflow, value in the environment (secret manager) |
| Human reviews | replace `approve_all` with a real policy |
| Audit | `JsonlAuditSink` (or SQL) + `PETRI_AUDIT_KEY`: signed chain, regular `audit-verify` |
| Resumption | `FileCheckpointStore` on a local disk (or a custom storage) |
| External effects | payments, e-mails, messages wrapped in `Idempotent` with a durable effect store (`FileEffectStore`, a reconciler or the human review queue), the idempotency key sent to the provider ([External effects](effects.md), [Idempotent external effects](idempotency.md)) |
| Success states | `net.success` declared, failures routed to failure states, `require_output` where an output is the result |
| Outputs | `output_guard: {policy: block}` (or `redact`/`review`), `output_schema` on business results ([Executors](executors.md#output-guard)) |
| Retention | `retention="30d"` or a scheduled `purge`; finished runs keep no raw data (default since 0.6.0) |
| Routing | GLiNER calibrated on your data, ideally conformal prediction |
| Supply chain | `revision:` (40-character commit) and `sha256:` pinned, `PETRI_DECIDE_STRICT_SUPPLY_CHAIN=1` |
| Deadlines | `timeout` (60 s by default, total deadline of the call) suited to your models |
| Monitoring | `OtelObserver` + your alerts on `execution_failed` and fallbacks |
| All of the above | `profile: production-strict`: refuses to start when one is missing ([below](#the-production-strict-profile)) |

## The `production-strict` profile

Opt-in (the default profile changes nothing): `profile: production-strict` at the root of
the workflow, or `Orchestrator(..., profile="production-strict")`. At construction, the
orchestrator checks every item below and raises one `StrictProfileError` (a
`ConfigError`) listing **all** the failing checks, each with its name and what to change.
`petri-decide doctor workflow.yaml` (or `doctor --profile production-strict` for a
workflow not yet declared strict) reports the checks that depend on the workflow and
the environment; audit destinations, checkpoint store and parallelism are checked when
`run` / `resume` start.

| Check | Refused when | What to do |
|---|---|---|
| `no_audit` | no audit destination | `audit=JsonlAuditSink(...)` or `DbApiAuditSink` (CLI `--audit`) |
| `audit_without_history` | an audit destination cannot read back the events of a run (`run_history`), so resumption could not refuse an earlier checkpoint | `JsonlAuditSink` or `DbApiAuditSink`; a custom sink implements `run_history(run_id)` (`audit.history.SupportsHistory`); an OpenTelemetry or other copy beside one of them is waived with a justified exception. The check only verifies that `run_history` exists: a custom sink whose `run_history` always returns `None` passes it and then protects nothing (run `AuditSinkContract` on it) |
| `unsigned_audit` | no audit key: audit chain and checkpoints not signed | `PETRI_AUDIT_KEY` (random, at least 32 characters; weak keys are always refused) |
| `approve_all_reviewer` | a reviewer is `approve_all` (declared, `trial_only` or implicit) | `interactive`, `reject_if_matches` or `Orchestrator(human=...)` |
| `no_output_guard` | an executor transition has no output policy, or policy `allow` | `output_guard: {policy: block}` (or `redact` / `review`) |
| `executor_without_timeout` | an executor sending to a model has `timeout` `None` (or none declared) | `timeout: 60` |
| `unbounded_response` | an executor sending to a model has no `max_tokens` | `max_tokens: 1024` (the HTTP response is also bounded by `max_response_bytes`) |
| `unpinned_model` | an executor's model name has no dated snapshot (`gpt-4o-2024-08-06`, `claude-3-5-sonnet-20241022`), numbered revision (`gemini-1.5-pro-002`, `gpt-4-0613`) or digest (`name@sha256:...`), or is a model object | pin the version, or declare a justified exception (gateway that pins it) |
| `unverified_supply_chain` | a routing or detection model is not pinned (`revision`, `sha256`) | see [Supply chain](#supply-chain-models-and-exports) |
| `memory_storage` | `MemoryAuditSink` or `MemoryCheckpointStore` | `JsonlAuditSink` / `FileCheckpointStore` |
| `no_durable_checkpoints` | no checkpoint store (no resumption after a crash) | `checkpoints=FileCheckpointStore(DIR)` (CLI `--checkpoints`) |
| `effect_without_lifecycle` | an executor wrapped in `Idempotent` uses a receipt store (an unknown outcome is neither reconciled nor reviewed), an in-memory effect store, or `on_unknown="retry"` (an unknown outcome is sent again blindly) | `Idempotent(executor, FileEffectStore(folder), reconciler=...)`; without a reconciler, unknown outcomes go to the human review queue (accepted). Executors not wrapped in `Idempotent` are not known to have an external effect and are not checked |
| `checkpoints_without_coordinator` | a checkpoint store without a run coordinator: no lease expiry (a hung worker keeps its run) and no fencing of a worker whose run was taken over | `coordinator=FileRunCoordinator(DIR)` (processes of one host, local disk; [Persistence](persistence.md#run-coordinator-leases-and-fencing-adr-0003)) |
| `checkpoint_store_without_freshness` | custom store without `save_freshness` / `load_freshness` | implement `SupportsFreshness` ([Persistence](persistence.md)) |
| `uncalibrated_routing` | a decision point whose router is a model (not `keyword`) has no `conformal` file | `petri-decide calibrate --conformal`, then `conformal: <file>` |
| `pii_destination_without_policy` | an executor is outside the egress guard (`egress_guard: false`, `egress_exempt`) without declaring `sends_to_llm = False` | keep the guard |
| `unbounded_concurrency` | `max_workers` or the `run_many` concurrency above 64 | lower it |
| `no_call_budget` | executors send to a model and `net.max_calls` is not set | `net.max_calls` (proven by `verify`) |
| `unverified_net` | `require_verified=False` | keep the proof |

Exceptions are explicit and justified: `strict_exceptions: {unpinned_model: "internal
gateway, version frozen on the server side"}` (or `Orchestrator(strict_exceptions=...)`;
justification of at least 10 characters). An exception relaxes only its check; the
exceptions actually used are written in `Orchestrator.provenance` (`profile`,
`strict_exceptions`) and in the `extra.profile` of each `run_started` audit event. Python
arguments take precedence over the workflow. The tooling commands (`verify`, `try`,
`calibrate`, `evaluate`, `fit-bias`, `migrate-checkpoints`) use the default profile; `run`
and `resume` apply the workflow's.

## API keys

A workflow **never** contains a key: only the name of the variable that holds it
(`api_key_env: SCW_SECRET_KEY`). The value is read again at each call (rotation without
restart), wrapped in `Secret` (never shown by `repr`, logs or the audit), and error
messages only mention the name of the variable. A variable that is declared but missing
raises `ExecutionError` **before** anything is sent ("no request sent"); `doctor` reports
it right after installation. `.env.example` (created by `init`) only contains names;
`.env` is excluded by `.gitignore`. In Python, prefer `api_key_env=` to `api_key=`; if
you pass the key directly, wrap it: `api_key=Secret(value)`.

Authentication errors explained: `HTTP 401` (key missing or refused), `HTTP 403`
(invalid key at Scaleway, or insufficient rights), see
[Executors](executors.md#http-errors-explained).

## Human reviews

`approve_all` approves everything: it is not a review. `verify` and `doctor` warn about
it; `petri-decide run` refuses any automatic approval (reviewer missing from `humans`, or
declared `approve_all`, since 0.8.0) without `--allow-approve-all`. In production: `interactive` (terminal),
`reject_if_matches`, or your own policy (`Orchestrator(human={"default": my_policy})`,
any function `my_policy(task) -> bool`, for example backed by a validation queue). See
[Governance](governance.md).

## Signed audit

```bash
export PETRI_AUDIT_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
petri-decide run workflow.yaml requests.jsonl --audit audit.jsonl
petri-decide audit-verify audit.jsonl          # exit code 1 if modified, truncated, reordered
```

Without a key, the chain is a SHA-256: it detects accidental tampering, not a forgery by
someone who rewrites the whole file. With `PETRI_AUDIT_KEY` (at least 16 random
characters), each event is signed (HMAC-SHA256); the key is never written in the audit
or in the logs. Keep it in a secret manager, separately from the audit files. The audit
is *fail-closed*: if the destination fails, the run stops before calling the executor.
`JsonlAuditSink` syncs each line to disk (`fsync`) by default; `fsync="per_run"` (0.6.0)
only waits for the disk at the end of each run. The file stays open: close the
orchestrator (`with Orchestrator(...) as orch:` or `orch.close()`), which closes its
sinks; after a log rotation (file moved), the next event recreates the file.

## Resumption, locks and concurrency

`FileCheckpointStore("checkpoints/")` saves the state after each step (atomic and synced
write); `resume(run_id)` resumes at the last validated step (the interrupted step is
replayed: *at least once*; wrap side effects in `Idempotent`, see
[Idempotent external effects](idempotency.md)). Only one process at a time runs
a given `run_id`: a system lock (`flock` on POSIX, `msvcrt.locking` on Windows), released
automatically if the process dies; a second concurrent `run`/`resume` raises
`RunLockedError` naming the holder. The folder must be on a file system that passes the
locks on (local disk, NFSv4; some SMB mounts do not).

**Limits of the lock** (0.7.0, documented): it protects one folder seen by the processes
of **one** host, or several hosts on a file system whose locks are reliable. It is not a
distributed lock: NFSv3 without `lockd`, SMB mounts without byte-range locks, FUSE
mounts of object storage (S3, GCS, Azure Blob) and a folder synchronized between
machines (Dropbox, rsync) do not pass it on, and two hosts can then run the same
`run_id` at once (double execution, two audits for one run). In a multi-host deployment,
give each `run_id` to one consumer upstream (a queue partitioned by `run_id`, a
database row taken with `SELECT ... FOR UPDATE SKIP LOCKED`) and keep
`FileCheckpointStore` on a local disk, or implement a `CheckpointStore` with
`claim`/`release` backed by your database. A lock lost with its host (network partition)
is released by the OS only when the process dies. `run_many(..., concurrency=4)` and
`run --concurrency N` run several runs in parallel within a process (`run_many` reads
its inputs lazily, at most `2 × concurrency` in flight). Parallel executors of a batch
share **one thread pool per orchestrator** (`max_workers`), released by `close()`.

Routers (0.6.0): a router class may declare `thread_safe = True` to be called
concurrently; otherwise one lock per router **instance** serializes it, even when it is
shared by several points. `keyword` and `gliner-onnx` are thread-safe (ONNX inferences
run in parallel; `serialize: true` for a runtime that is not), `gliner` and
`gliner-entities` serialize their PyTorch model internally, and `token-pii` serializes its
model (ONNX or PyTorch) with one lock per loaded model.

## Retention

A checkpoint contains the text of the request and the outputs **in clear text**.

```python
import petri_decide
from petri_decide import FileCheckpointStore

petri_decide.load("workflow.yaml", checkpoints=FileCheckpointStore("ck/"), retention="30d")
```

purges, after each run (at most once a minute, **in a background thread** since 0.6.0:
the request does not wait), the checkpoints of finished runs older than 30 days;
`close()` waits for a purge in progress. Or schedule `orch.purge()` (synchronous) or
`petri-decide purge ck/ --older-than 30d`.
The raw data are erased from the checkpoint as soon as the run ends (default since
0.6.0; `keep_finished_data=True` keeps them). The audit itself only contains
fingerprints, and none at all without audit key.

## Supply chain (models and exports)

A GLiNER model without a 40-character commit `revision:`, or an ONNX export whose
`gliner_onnx.py` has no `sha256:`, is loaded with a `SupplyChainWarning`, not refused:
petri-decide cannot know the right commit or digest for you, and refusing would break every
existing configuration. The risk is that a new upload of the model repository, or a
modified export, changes the routing silently; for `gliner_onnx.py`, it is code executed
at load time. Pin both, check with `petri-decide doctor`, then turn on the strict mode, so
that an unpinned model or export is refused with a `ConfigError` when it is built:

```bash
PETRI_DECIDE_STRICT_SUPPLY_CHAIN=1 petri-decide run workflow.yaml "…"
PETRI_DECIDE_STRICT_SUPPLY_CHAIN=1 python app.py
```

`1`, `true`, `yes` or `on` turn it on; `0`, `false`, `no`, `off` or an empty value leave the
warning; any other value is refused. In Python,
`warnings.simplefilter("error", SupplyChainWarning)` (`SupplyChainWarning` from
`petri_decide`) before building the routers has the same effect in-process. Do not name this category in Python's `-W` option or in `PYTHONWARNINGS`:
Python reads them before the installed package is importable, prints "invalid module
name" and ignores the filter.

## Routing calibration

Measure the routing on **your** requests: disjoint labeled sets, `calibrate
--target-accuracy`, separate check, then ideally conformal prediction
(`--conformal --alpha 0.05`), which guarantees the coverage instead of estimating it.
Recalibrate at each change of model, descriptions or type of requests. Complete approach:
[Calibration guide](calibration.md).

## Deadlines and model errors

`timeout` (default 60 s) is the **total** deadline of an LLM executor call, retries and
tools included; `timeout: null` disables it. Exceeding it raises `ExecutionError`
("total deadline exceeded"), which the net handles like any failure (`on_failure`,
budgeted retry, human review). The common HTTP codes (401, 403, 404, 422, 429, 5xx) are
translated into messages that say what to check, without copying the server response.

## Monitoring (OpenTelemetry)

```python
import petri_decide
from petri_decide import JsonlAuditSink, OtelObserver

workflow = petri_decide.load("workflow.yaml", audit=[JsonlAuditSink("audit.jsonl"), OtelObserver()])
```

`OtelObserver` (extra `[otel]`) emits one span per audit event (scalar attributes, no raw
data) through the `TracerProvider` that your application configures
(`opentelemetry-sdk` + OTLP exporter). Useful alerts: rate of `execution_failed`, share
of fallbacks (`reason` `below_tau`, redirections by constraint), run duration,
`RunLockedError`.

### Metrics without OpenTelemetry (0.7.0)

```python
from petri_decide import JsonlAuditSink, MetricsSink, Orchestrator

metrics = MetricsSink()
orch = Orchestrator("workflow.yaml", audit=[JsonlAuditSink("audit.jsonl"), metrics])
orch.run("Compare les offres A et B et recommande la meilleure.")
snapshot = metrics.snapshot()  # dict; metrics.prometheus() for a /metrics endpoint
```

`MetricsSink` aggregates the audit events (counts and histograms, keyed by names of the
configuration, never a request text): per transition, executions, failures **by error
type**, latency histogram; per decision point, decisions, automatic routes, fallbacks
and count per reason; flags raised (`pii`, `secret`...); retries (an execution started
again in the same run; replays after a resumption are not counted); runs started,
resumed, finished per final state, with their latency. Memory is bounded
(`max_in_flight` runs followed at once). The latency of a transition is that of its
executor (the configuration maps one to the other).

**Saturation of the batch pool**: `orch.stats` adds `batch_pool_workers`
(`max_workers`), `batch_pool_tasks` (executions run in parallel on it), `batch_pool_waits`
and `batch_pool_wait_ms` (executions that waited for a free worker, and how long),
`batch_pool_peak` (most workers busy at once). Waits growing with the traffic mean
`max_workers` is too low: size it at least `concurrency × width of the widest
fan-out`.

### Load measures (0.7.0)

`python benchmarks/load.py` runs the claims example (fan-out, fan-in, two decision
points, payment) with executors that wait like a remote service. Measured on one
4-core Linux container, Python 3.13, `max_workers=8`, 200 runs per row:

| Scenario | Concurrency | Throughput | Run p50 | Run p95 | Pool waits |
|---|---|---|---|---|---|
| executors without delay | 1 | 736 run/s | 1.2 ms | 2.0 ms | 1/300 |
| executors without delay | 8 | 859 run/s | 9.3 ms | 15.8 ms | 212/300 |
| executors 20 ms | 1 | 17.5 run/s | 62 ms | 83 ms | 0/76 |
| executors 20 ms | 8 | 134 run/s | 62 ms | 84 ms | 25/300 |
| executors 20 ms | 32 | 238 run/s | 146 ms | 171 ms | 300/300 (23.6 s) |
| coverage service down (20 ms timeout) | 8 | 181 run/s | 42 ms | 64 ms | 47/300 |

Reading: the framework costs about **1.2 ms of CPU per run** of this workflow (4.8 ms
before 0.7.0: two thirds went into the PII detector, which checked the same request
text for every executor; its result is now cached per text fingerprint, without the
text). The CPU part is serialized by the GIL, so concurrency helps for executors that
wait (I/O), not for the framework itself. At concurrency 32 with 8 workers, every
parallel execution waits for a worker and p50 doubles: the saturation shows in
`batch_pool_waits`. With the coverage service down, the 150 fan-out runs take the
degraded branch to the expert review and still end paid; the failures are counted as
`ConnectionError` on `check_coverage`. These figures are for this machine and this
workflow; measure yours with the same script.

## Logging

petri-decide logs through the standard `logging` module, under the `petri_decide`
logger (and its children such as `petri_decide.routing.gliner`). The package only
installs a `logging.NullHandler`: nothing is printed unless your application configures
logging. To see the library's warnings (for example an INT8 GLiNER export, or a GLiNER
point whose `max_chars` is high):

```python
import logging

logging.basicConfig(level=logging.WARNING)
logging.getLogger("petri_decide").setLevel(logging.INFO)
```

Log records never contain request texts or model outputs, only configuration names and
paths, like error messages.

Since 0.6.0 the orchestrator logs, at `WARNING`, every router failure (routed to the
fallback), execution failure, hook failure and egress block, and at `ERROR` a failure
without `on_failure` that stops a run, with the `run_id`, the point or transition and
the error **type**. `orch.stats` counts them (`runs`, `router_errors`,
`execution_failures`, `hook_failures`, `egress_blocked`, `fatal_failures`, and since 0.7.0
`output_redacted`, `output_review` and the `batch_pool_*` gauges): alert when
`router_errors` grows, which means the traffic goes to the fallback (model not loaded,
corrupted file...).

## Windows

Supported (tested in CI on `windows-latest`) with the same guarantees, except syncing the
folder after a rename, which does not exist on Windows. Details:
[Persistence](persistence.md#windows).

## Known limits

- The quality of the answers and the accuracy of the routing are measured, they are not
  proven. The GLiNER routers are tested with doubles and a real ONNX export: validate on
  your data with the real weights.
- The built-in `pii` detector (regular expressions and checksums) sees neither names nor
  postal addresses without a number: plug in your own
  (`Orchestrator(detectors={"pii": ...})`), or the `token-pii` or `gliner-entities` detector.
- An executor **without** `on_failure` falls outside the proof: its failure stops the run
  (`RunError`), which `verify` reports.
- A model call made by custom code without `task.charge()` / `task.record()` is not
  counted, hence not bounded.
- Resumption is *at least once*; audit chaining is per run (deleting a whole run from a
  file cannot be seen from the file alone).
- The state space is explored exhaustively (200,000 states by default): suited to
  business workflows, not to unbounded nets.
