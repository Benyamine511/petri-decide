# Conformance kit for adapters

petri-decide accepts your own adapters: a checkpoint store backed by your database, an
audit sink, a receipt store for idempotent executors, a router or detector, a model
executor, a human review policy. The orchestrator relies on more than their Python
signature. **`petri_decide.testing`** gives one contract per protocol: a class whose
`test_*` methods check that behavior. Run it against your adapter in your own test
suite.

## Use

Subclass the contract in a test module, under a name starting with `Test`, and say how
to build your adapter:

<!-- doc-test: fragment (MyStore is your own class) -->
```python
from petri_decide.testing import CheckpointStoreContract


class TestMyStore(CheckpointStoreContract):
    def make_store(self, directory):
        return MyStore(directory)  # your store, its files (if any) in directory

    def write_raw(self, directory, store, run_id, raw, *, freshness=False):
        # optional: put damaged bytes where the store keeps this run
        suffix = "freshness" if freshness else "json"
        (directory / f"{run_id}.{suffix}").write_bytes(raw)
```

```bash
pytest -rs tests/test_my_store.py
```

The contracts only import petri-decide and the standard library: `petri_decide.testing` is
part of the package (no extra to install), is imported only by your tests, and adds no
runtime dependency. They are plain classes: pytest collects them through your `Test*`
subclass, and `unittest` works too (mix in `unittest.TestCase`). A check that does not
apply is **skipped with its reason** (`unittest.SkipTest`, shown by `pytest -rs`): an
optional capability your adapter does not implement, a store declared not durable
(`durable = False`), a hook you did not implement. It is never passed silently.

Why a public module rather than files under `tests/`: the test folder is not installed
with the package, so a third-party adapter could not import it; a module of the package
is versioned with the protocols it checks.

## What each contract checks

| Contract | Hook(s) to implement | Checks |
|---|---|---|
| `CheckpointStoreContract` | `make_store(directory)`; optional `write_raw`, `durable` | protocol; exact JSON round trip; replacement; isolation from the caller (no shared dictionary); idempotent `delete` and `list_runs`; unsafe `run_id` refused (`CheckpointError`, nothing written outside); a failed save keeps the previous state; durability across instances; concurrent saves of different runs and of one run, readers never see a partial state; damaged data (torn JSON, invalid UTF-8, JSON that is not an object) raises `CheckpointError` without its content. When implemented: freshness records (round trip, isolation, durability, deleted with the run, damaged record), claims (exclusive, across instances, concurrent claims admit one holder), purge (finished runs only, records too, claimed run kept). End to end: run and resume with the orchestrator, finished checkpoint without raw content, an earlier checkpoint put back is refused (`StaleCheckpointError`) |
| `ReceiptStoreContract` | `make_store(directory)`; optional `write_raw`, `durable` | protocol; in flight then done; complete without begin; idempotent release; any key, keys distinct, nothing written outside; isolation of the stored value; a value that is not JSON is refused and the receipt is kept; durability; concurrency; damaged receipt raises `ReceiptError` without content; an `Idempotent` executor calls once, also across instances |
| `AuditSinkContract` | `make_sink(directory)`; `read_back(sink, directory)` | protocol; events kept in order with their fields; concurrent emits all kept, whole, in order per run; `close` twice; `run_history` consistent with the events (when implemented; required by `production-strict`, check `audit_without_history`); an orchestrated run recorded from `run_started` to `run_finished`, contiguous `seq`, no raw content |
| `RouterContract` | `make_router()`; optional `labels`, `instruction`, `texts` | protocol; one probability per label, finite, in [0, 1], sum at most 1, also for an empty and a 25 000-character text; deterministic; concurrent calls agree when declared `thread_safe`; description JSON without content |
| `DetectorContract` | `make_detector()`; `positives`, `negatives` | strict `bool` answers, also for empty, control characters and a text of `EGRESS_MAX_CHARS`; synthetic positives and negatives; deterministic and consistent across threads; description without content |
| `LLMExecutorContract` | `make_executor(base_url, ...)`; optional `bounds_response_size` | declares it sends to a model; the settings read by `production-strict` (timeout, max_tokens, pinned model); no key in `repr` or description; one execution = one request and one counted call, `max_tokens` sent; total deadline; HTTP 400/401/429/500/503, malformed answer, unreachable server: `ExecutionError` without the key or the prompt, no hidden retry; oversized answer refused. Runs against a local OpenAI-compatible server on the loopback (`LocalModelServer`) |
| `HumanPolicyContract` | `make_policy()`; optional `cases` | strict `bool` answers, also on control characters; view unchanged; stated cases; works as the reviewer of a run |

| `RunCoordinatorContract` | `make_coordinator(directory, clock)`; optional `durable` | protocol; lease with token 1 and its expiry; a live lease refuses another acquire; an expired lease is taken over with a higher token; a stale lease is fenced off (`FencedOffError`) **before** its write runs, the new holder is not disturbed; an expired lease can neither renew nor write; renewal extends the lease; releasing another holder's lease is refused, releasing twice is harmless; release then acquire increases the token; generations only move forward (1 starts over); a failed write records no generation; concurrent acquires admit exactly one holder; tokens survive a restart (durable); runs are independent; invalid TTL and `run_id` refused; an orchestrated run releases its lease. `clock` is a `ManualClock`: deterministic, no sleeping |

| `EffectStoreContract` | `make_store(directory)`; optional `durable` | protocol; exact round trip of a record; compare-and-set on the version (`EffectConflictError`); concurrent first writes and concurrent transitions from one version admit exactly one; `records` lists every record; any key, keys distinct; isolation from the caller; a failed write keeps the previous record; durability across instances; errors without content; an `Idempotent` effect sends once and escalates an unknown outcome |
| `ReconcilerContract` | `make_reconciler(directory)`; `prepare(directory, key, outcome)` (sets the synthetic remote side up) | protocol; each outcome reported as a `Reconciliation`; a success carries its result as JSON; a key unknown to the remote side is never reported as done; stable answers; an unknown effect is settled without a blind send |

`ReceiptStoreContract` also checks `begin_if_absent` when implemented: of 8 concurrent
callers, exactly one records the call in flight.

## Built-in adapters

`tests/test_conformance_builtin.py` runs the contracts against every built-in adapter;
`tests/test_conformance_kit.py` checks that deliberately broken adapters fail the check
made for their defect.

| Adapter | Result |
|---|---|
| `MemoryCheckpointStore` | passes; durability and damaged-data checks skipped (in memory) |
| `MemoryRunCoordinator`, `FileRunCoordinator` | pass (memory: restart check skipped) |
| `FileCheckpointStore` | passes |
| `MemoryReceiptStore`, `FileReceiptStore` | pass (memory: durability and damaged data skipped) |
| `MemoryEffectStore`, `FileEffectStore` | pass (memory: durability skipped) |
| `MemoryAuditSink`, `JsonlAuditSink`, `DbApiAuditSink` (SQLite) | pass (memory: no `run_history`, no `close`) |
| `OtelObserver` | passes when `opentelemetry-sdk` is installed (no `run_history`) |
| `KeywordRouter`; `pii` and `secret` detectors | pass |
| `OpenAICompatible`, also wrapped in `Idempotent` | passes |
| `PydanticAIExecutor` | passes, except the answer size: **no response size bound** (open item, the check is skipped and declared) |
| `ApproveAll`, `RejectAll`, `RejectIfMatches`, `Interactive` | pass |
| `GlinerRouter`, `GlinerOnnxRouter`, `StrandsDeciderRouter`, `token-pii` and `gliner-entities` detectors | skipped unless their extra **and** model files are available locally (the suite downloads nothing) |
