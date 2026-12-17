# Changelog

Entries from 0.5.0 on are in English. Earlier entries (0.4.2 and before) are kept in
French, as they were published; a French README is available in
[README.fr.md](README.fr.md).

## 0.9.0 — 2026-12-17

Minor release built on 0.8.1: production hardening. State files now carry a format
version and a freshness record, and stale restored copies are rejected at resumption;
an opt-in `production-strict` profile; a conformance kit for adapters; a run
coordinator with leases and fencing tokens (one host); an explicit lifecycle for
external effects, with reconciliation and human review. The default profile keeps the
0.8.1 behaviour except for the changes listed below. Design notes: ADRs 0001 to 0009
(`docs/adr/`, in the repository only). Upgrade guide:
[docs/migration-0.9.0.md](docs/migration-0.9.0.md).

### Behaviour changes (read before upgrading)

- **`production-strict` refuses to start** when a protection is disabled or weak, and
  lists every failing check in one `StrictProfileError`. It is opt-in: nothing changes
  with the default profile. Exceptions must be named and justified
  (`strict_exceptions`).
- **`ReceiptError` now stops the run** instead of taking the `on_failure` branch: an
  unreadable receipt, effect record or list of begun effects leaves `run` or `resume`
  with `ReceiptError`, the executor is not called and the checkpoint stays unfinished.
  Repair or restore the file, then resume; do not delete it.
- **`petri-decide effects resolve` refuses instead of warning** when an effect was
  written under a coordinator's lease and `--leases` is missing, or when the
  `--leases` directory does not exist or holds no lease file of the run.
- **New checkpoint format `checkpoint@3`** and a freshness record per run. 0.8.1 files
  are read and resumed unchanged; 0.8.1 cannot read `checkpoint@3` (finish active runs
  before a downgrade). Resumption refuses a checkpoint older than the last one written
  for its run (`StaleCheckpointError`).
- **State format migration command:** `petri-decide migrate-checkpoints CONFIG
  --checkpoints DIR --audit FILE` (or `Orchestrator.migrate_checkpoints()`) rewrites
  0.8.1 checkpoints in the current format after the checks of a resumption, without
  executing anything. `--allow-unchecked` migrates without the audit, with a warning.
- **`verify_audit` is stricter:** an event after the `run_finished` of its run is an
  error (a normal run never produces one).

### Known limits

- The run coordinator works on **one machine** only (processes sharing a local
  folder). It is not a distributed lock; a coordinator for several hosts is not part
  of this release.
- **No exactly-once guarantee** for external effects: at most one send attempt per
  idempotency key under a valid lease, plus reconciliation; an effect whose outcome is
  unknown waits for the integrator's reconciler or a person.
- Freshness checks do not cover an audit restored to the same earlier point as the
  checkpoint, or an audit that cannot be read back at resumption (the
  `production-strict` profile refuses such a sink). Without an audit key, checkpoints
  and freshness records are only fingerprinted, not signed.
- No KMS integration, no external (WORM) audit anchoring, no pseudonymisation in this
  release. PII detection reduces risk; it does not detect every personal datum.

### Changed

- **Development tools pinned.** `mypy`, `ruff` and `types-PyYAML` are pinned to exact
  versions in the `dev` extra, and the test tools (`pytest`, `pytest-cov`, `hypothesis`,
  `opentelemetry-sdk`, `build`) to compatible ranges, so that CI gives the same lint and
  type-check results from one run to the next. No change for users of the package.
- `SECURITY.md` lists the supported versions (0.9.x).
- **Versioned durable formats.** Checkpoints are written as `checkpoint@3`, with
  `format_version`, `writer` and a `generation` that increases at each save (covered
  by the signature). Receipts and audit heads also carry `format_version` and `writer`
  (optional fields: 0.8.1 still reads them), and each run declares its audit format in
  the `extra` of `run_started`. Files written by 0.8.1 (`checkpoint@2`, receipts,
  audits, heads) are read and resumed unchanged; a file written by a newer petri-decide
  is refused with an error naming its writer. **Downgrade:** 0.8.1 refuses a
  `checkpoint@3`; finish the active runs before going back.
- **Checkpoint freshness hardening.** `FileCheckpointStore` and `MemoryCheckpointStore`
  keep a signed freshness record per run (`RUN_ID.freshness` for files, new optional
  protocol `persistence.SupportsFreshness`); resumption refuses a checkpoint older than
  the last one written for its run with the new `StaleCheckpointError` (a
  `CheckpointError`). Measured cost: about 1.3 ms per run with file checkpoints on the
  reference machine.
- **Resumption reads the run's audit.** When a JSON Lines audit sink is configured,
  resumption refuses (`StaleCheckpointError`) a checkpoint that the audit shows to be
  earlier than its run: run already finished, events beyond the checkpoint, or a
  resumption generation that does not advance. A run written by 0.8.1 gets its
  freshness record the first time it is resumed, even when finished. The
  `production-strict` profile resumes only migrated checkpoints.
- **`migrate_checkpoints` checks the audit:** a JSON Lines audit is required
  (`--audit FILE`; `--allow-unchecked` / `allow_unchecked=True` to migrate without it,
  with a warning); a checkpoint the audit shows to be earlier than its run is left
  unmigrated and reported.
- Resumption refuses a checkpoint stored under another `run_id` than its own.
- **A run interrupted between `run_finished` and its final checkpoint is completed** at
  resumption when its audit is read (no execution, no new event), instead of being
  refused.
- **`DbApiAuditSink` can read back a run** (`run_history`): resumption and migration
  check the checkpoint against a database audit too. **Under `production-strict`, every
  audit destination must be able to read back a run** (new check
  `audit_without_history`): an OpenTelemetry or custom sink without `run_history` needs
  a justified exception. Without such a destination, the default profile keeps the
  documented limit: an earlier checkpoint restored with its record is not refused.
- An audit that cannot be read at resumption or migration (permissions, invalid UTF-8,
  line about the run longer than 4 MiB) raises the new `AuditUnreadableError` (a
  `CheckpointError` naming the file only): nothing is resumed.
- `Idempotent` exposes the `timeout`, `max_tokens`, `model`, `model_name` and
  `model_settings` of the wrapped executor, so that the `production-strict` profile
  checks a wrapped model executor correctly; `doctor` reports a failing proof as
  `unverified_net` under the profile.
- The sdist no longer ships the maintainers' working documents (`docs/production/`,
  `docs/adr/`).
- **`verify_audit` is stricter:** an event after the `run_finished` of its run, or a
  resumption from a checkpoint generation that is not newer than an earlier one, is now
  an error (never produced by a normal run).

### Added

- **Run coordinator (one host): leases, fencing tokens, versioned writes** (ADR 0003).
  New `coordinator=` and `lease_ttl=` arguments of `Orchestrator`; new protocol
  `RunCoordinator` with `MemoryRunCoordinator` and `FileRunCoordinator` (processes of one
  host sharing a local folder; not a distributed lock). A worker whose lease expired and
  was taken over is refused before writing a checkpoint, a freshness record or an
  `Idempotent` receipt (new `FencedOffError`, a `LeaseLostError`, itself a
  `CheckpointError`); a worker whose renewal fails stops before its next write or
  external effect. Without `coordinator=`, nothing changes (same run lock, same errors).
  Under `production-strict`, a checkpoint store requires a coordinator (new check
  `checkpoints_without_coordinator`). Measured cost with file checkpoints: about +1.6 ms
  per run (docs/persistence.md). The conformance kit gains `RunCoordinatorContract` and
  `ManualClock`.

- `Orchestrator.migrate_checkpoints()` and `petri-decide migrate-checkpoints CONFIG
  --checkpoints D`: optional rewrite of 0.8.1 checkpoints in the current format, after
  the checks of a resumption, without executing anything.
- `petri_decide.persistence.formats`: the list of durable formats, their readable
  versions and the compatibility policy.
- **`production-strict` profile (opt-in).** `profile: production-strict` in the workflow
  or `Orchestrator(profile="production-strict")` refuses to start when a protection is
  disabled or weak (unsigned or missing audit, `approve_all`, no output guard, model
  executor without `timeout` or `max_tokens`, unpinned model, unpinned routing model,
  in-memory or missing checkpoint store, store without freshness records, uncalibrated
  model router, executor outside the egress guard, parallelism above 64, no
  `net.max_calls`, proof disabled), listing every failing check in one
  `StrictProfileError`. Exceptions are named and justified (`strict_exceptions`) and
  recorded in the provenance and the audit. `petri-decide doctor` reports the same
  checks (`--profile production-strict`). The default profile is unchanged.
- **Conformance kit for adapters** (`petri_decide.testing`): one contract per protocol
  (checkpoint store, receipt store, audit sink, router, detector, model executor, human
  review policy) that a third-party adapter runs in its own tests; it checks atomicity,
  durability, concurrency, behavior after a failed write, expected errors, formats and
  that error messages carry no content. Every built-in adapter runs it; standard library
  only, no new dependency. See docs/conformance.md.

- **External effect lifecycle** (ADR 0004). `Idempotent(executor, FileEffectStore(DIR),
  reconciler=...)` records each effect (format `petri-decide/effect@1`) through explicit
  states: IN_FLIGHT is written before the send with the key and the lease token; an
  interrupted or timed-out call becomes UNKNOWN and is never sent again blindly; it is
  settled by the integrator's `Reconciler` or waits for a person (ESCALATED), the run
  stopping with `EffectReviewRequired`. New `ReviewQueue` and `petri-decide effects
  list|show|resolve|summary`; one `effect` audit event per execution. Guarantee: at most
  one send attempt per idempotency key under a valid lease, plus reconciliation; no
  exactly-once claim. `FileEffectStore` reads 0.8.1 receipts in place; `Idempotent` with
  a receipt store is unchanged. Measured cost: p50 about 0.8 ms per effect with
  `FileEffectStore` on the reference machine (`benchmarks/effect_costs.py`).
- `OpenAICompatible(idempotency_header="Idempotency-Key")` sends the idempotency key;
  `max_abandoned_calls` (default 16) bounds the calls still running after their deadline.
- `production-strict`: new check `effect_without_lifecycle`.
- Conformance kit: `EffectStoreContract`, `ReconcilerContract`; `ReceiptStoreContract`
  checks `begin_if_absent`.

### Fixed

- Effect store: a record file that disappeared (deleted) is no longer read as "never
  sent". Each run keeps the list of the effect keys it began; a missing record of a
  begun key goes to human review, never sent again.
- `petri-decide effects resolve` without `--leases` refuses an effect written under a
  run coordinator's lease, and a `--leases` directory that does not exist or holds no
  lease file of the run. Effects written without a coordinator (the 0.8.1 run lock,
  token 1) are resolved without `--leases`. Effect records carry an optional `leased`
  field; older records load unchanged.
- **Behaviour change:** an unreadable receipt (`Idempotent` with a plain receipt store,
  as in 0.8.1), like an unreadable effect record or per-run list of begun effects, now
  stops the run: `ReceiptError` leaves `run` or `resume`, even when the transition has
  an `on_failure` branch, which is no longer taken. The checkpoint stays unfinished and
  the executor is not called. Recovery: repair or restore the file, then resume; do not
  delete it (see docs/idempotency.md, "Unreadable receipts").
- The built-in receipt stores record a call in flight atomically (`begin_if_absent`): two
  concurrent executions of one key no longer both call the executor.
- Without an audit key, a `run_finished` event that does not match its hash is reported
  as such (no audit key configured), instead of as not verifying with the audit key.
- Resumption: a run is marked complete from its audit only when the audit's
  `run_finished` event verifies with the audit key (hash, HMAC when keyed); otherwise
  resumption is refused with `CheckpointError`.
- `DbApiAuditSink.run_history` checks the per-event cap in UTF-8 bytes, like the JSON
  Lines audit, and reads the run in batches instead of loading it at once.
- `FileCheckpointStore.load` and `load_freshness` return `None` for a file deleted
  while being read instead of raising `CheckpointError`.
- Typing: `execution.settings.alias` is generic, so `OpenAICompatExecutor.system` and
  `output_model` keep their declared types (two `mypy --strict` errors with mypy 2.5).
  No runtime change.
- Found by the conformance kit: `FileCheckpointStore`: a damaged checkpoint or freshness record (invalid UTF-8, JSON
  that is not an object) raised a raw `UnicodeDecodeError`, `ValueError` or `TypeError`,
  whose message could quote the bytes read; it now raises `CheckpointError` naming the
  run only.
- Found by the conformance kit: `MemoryReceiptStore` keeps values as JSON text, like `FileReceiptStore`: a value that is
  not JSON is refused (the receipt stays in flight) instead of being kept as an object,
  and a stored value can no longer be changed through the caller's object or the one
  read back.

## 0.8.1 — 2026-12-11

Patch release built on 0.8.0: the fixes of the external audit of the published 0.8.0,
packaging and documentation. No public API removed.

### Fixed (external audit of 0.8.0)

1. **Pydantic AI wire-request cap bypassed by `settings={"max_retries": N}`.**
   Pydantic AI forwards `ModelSettings["max_retries"]` to the provider SDK, whose retries
   run under the `WrapperModel` of the cap: with `max_retries: 3` and `max_calls: 1`, the
   server received 4 requests. Now `settings.max_retries` other than `0` raises
   `ConfigError` at construction, and `max_retries: 0` is sent with every model request,
   which also disables the SDK retries of a model object (measured with a client at the
   SDK default `max_retries=2`: 3 requests received in 0.8.0, 1 in 0.8.1). **Behavior
   change:** a request now always carries `max_retries: 0`. `docs/executors.md` states
   what is capped: the calls to `Model.request` / `request_stream`.
2. **B2 bypassed by a `NaN` / `Inf` dict key.** `{float("nan"): 1}` was turned into the
   text `"NaN"` by the fingerprint before the non-finite check: the run ended `done`
   without checkpoint, and raised a raw `ValueError` out of `run()` with
   `MemoryCheckpointStore`. Keys and values are now checked: such an output takes
   `on_failure`, with or without checkpoint; a non-finite key has no fingerprint
   (`ValueError` of `stable_hash`).
3. **Quadratic `pii` detector and unbounded egress content.** The variant that joins
   digit groups separated by single letters (`_LETTER_GAPS`) was quadratic on
   `"6a " * n`. It is replaced by a linear scan, `join_letter_gaps`, equivalent to the
   0.8.0 regex (hypothesis 3 000 examples, 300 000 random texts checked, no difference).
   `detect_pii` measured:

   | input | 0.8.0 | 0.8.1 |
   |---|---|---|
   | `"6a " * 2000` (6 k characters) | 212 ms | 25 ms |
   | `"6a " * 8000` (24 k) | 3 135 ms | 99 ms |
   | `"6a " * 16000` (48 k) | 13 023 ms | 195 ms |
   | `"6a " * 20000` (60 k) | — | 233 ms (283 ms with `+"g"`) |

   The egress guard content (`text`, failure summary, `data`, `output`, `outputs`) is now
   bounded by **`EGRESS_MAX_CHARS = 200 000`** characters (10 times the default `max_chars`
   of a decision point, which only bounds the routed text). **Behavior change:** a longer
   content is blocked with the flag **`too_long`**, fail-closed, without running the
   detectors; this also applies to the output guard, which uses the same `EgressGuard`.
4. **`token-pii` model shadowed from the current directory.** `Path(model).is_dir()`
   looked in the cwd: `./org/model` replaced the Hub repository `org/model` silently, also
   in strict mode. The S8-2 contract of `strands-decider` now applies: a Hub id is never
   shadowed, a relative path is resolved from the configuration folder, an explicit path
   (`./`, `../`, `~`, absolute, `\`) that is not a directory raises `ConfigError` (no Hub
   fallback), and strict mode stays strict.
5. **Twin holes of B1.** A coroutine inside a `dataclass` of an output ended `done`, even
   with `output_guard: block`; the walk now enters dataclasses and Pydantic models, and
   closes every coroutine found. An output nested deeper than 200 levels raised a raw
   `TypeError` (with a checkpoint store) or `RecursionError` out of `run()`: it now takes
   `on_failure`. A `data` that deep raises a clear `TypeError` before the run starts.
6. **`strands-decider`.** After `clear_shared_models()`, a reused router reloaded the model
   outside the shared cache (a second copy, ~10 GB) and a second clear freed nothing;
   routers now look their slot up in the shared cache. A failed load was retried at every
   request: it is remembered and announced on stderr, and `petri-decide run` reports the
   runs that ended on `router_error`. `doctor` no longer shows `✓` for a checkpoint whose
   Qwen base model is not in the cache or whose files are not verified by sha256.
7. **Packaging.** The sdist lacked `README.fr.md`, `.github/` and `tests/data/`: `pytest`
   from the 0.8.0 `.tar.gz` failed 134 tests plus a collection error. `MANIFEST.in` is
   complete, and `tests/test_sdist_manifest.py` keeps it so. `pydantic-ai` 2.62/2.63 were
   accepted at runtime although the extra requires `>= 2.64`: the runtime check now also
   requires the `ModelFallback` capability (2.64).

### Documentation

- New `docs/migration-0.8.0.md`, linked from `README.md` and `README.fr.md`.
- `README.md`, `README.fr.md`, `docs/getting-started.md`, `docs/cli.md`: `strands-decider`
  next to GLiNER2 (recommended local router, GLiNER routers legacy), with its measured CPU
  cost (fp32 on CPU: 9.64 GB peak memory, p50 707 ms per decision, load 18.4 s, 8 threads,
  Python 3.13) against the lighter GLiNER2 fp32 ONNX export; extras `[token-pii]`,
  `[token-pii-torch]`, `[strands-decider]`; `init --template strands-decider`.
- `docs/executors.md` (wire cap and SDK retries), `docs/configuration.md` (egress bound
  `too_long`), `docs/routing.md` (`token-pii` model resolution), `docs/api.md` regenerated.

## 0.8.0 — 2026-12-11

Built on 0.7.1. Adds the `strands-decider` local router, the native `token-pii` detector
(former `feat/token-pii` branch, 0.7.0.dev0, merged in), a hard pre-send cap on the wire
requests of `PydanticAIExecutor`, and the fixes of the full-framework audit of the
published 0.7.1 and of the 0.8.0 reviews (Tests, RevueCode, SecOps).

### Added

- `strands-decider` router: Strands Decider 2B (Apache-2.0) as the local decision model,
  default `StrandsAgents/strands-decider-2B-qwen3.5-v1-2610` pinned by commit and sha256
  (model and `Qwen/Qwen3.5-2B-Base`), pickle files refused, extra
  `petri-decide[strands-decider]`, `init --template strands-decider`, `doctor` checks.
  See [docs/routing.md](docs/routing.md#the-strands-decider-router-080).

### Added (Pydantic AI wire-request cap)

Hard, pre-send bound on the wire requests of `PydanticAIExecutor` (design confirmed by the
Pydantic AI maintainers).

- **Wire-request cap**: `max_calls` now also caps the requests really sent by a
  `PydanticAIExecutor` call, **continuation segments included** (Anthropic `pause_turn`,
  OpenAI background polling). A capability returns a `WrapperModel` (`get_wrapper_model`)
  that counts and raises `BudgetExceeded` *before* each `request` / `request_stream`; a
  vetoed request is never sent. See [docs/executors.md](docs/executors.md).
- `PydanticAIExecutor(capabilities=[...])`: other Pydantic AI capabilities, e.g.
  `ModelFallback(...)` (each attempt is counted).

### Changed (Pydantic AI executor)

- With a model object or a provider other than OpenAI-by-name, the requests are now counted
  at the wrapper (each segment, also a request that fails) instead of
  `RunUsage.requests` (completed agent steps): a continued step used to count as 1.
- The `pydantic-ai` extra requires `pydantic-ai-slim >= 2.64` (`get_wrapper_model`
  appeared in 2.62, the `ModelFallback` capability in 2.64); an older one raises
  `ConfigError` at construction.
- A `FallbackModel` given as `model` raises `ConfigError` (its internal attempts would
  escape the cap): use the `ModelFallback` capability.
- Known limit: the *long decode* of Google stays inside the `google-genai` SDK and escapes
  the cap.

### Deprecated

- `gliner` and `gliner-onnx` routers: legacy, still supported (no runtime warning);
  `strands-decider` is the recommended local router.

### Fixed (full-framework audit of the published 0.7.1)

- **Async executors** (B1): an `async def` executor (function or `__call__`) is refused at
  construction (`ConfigError`); a coroutine or other awaitable returned by a synchronous
  executor takes `on_failure` (`ExecutionError`) and the coroutine is closed. In 0.7.1 the
  run ended `done` with the coroutine object as output, even with `output_guard: block`.
  Since the 0.8.0 reviews (Tests R8-3), the whole output is walked: an awaitable nested
  in a dict (key or value), a list, a tuple or a set (`{"c": coroutine}`), an
  `asyncio.Future` or an async generator object takes `on_failure` too, and every
  coroutine found is closed (no "never awaited" warning).
- **Non-finite floats** (B2): an output holding `NaN` or an infinity, even nested (or in a
  dataclass or Pydantic model), takes `on_failure` (`ExecutionError`). In 0.7.1 a raw
  `ValueError` of the JSON encoder escaped `run()`.

- **`evaluate --router` on a single-mapping `routing:`** (B3), the form `petri-decide init`
  writes: it crashed with a `TypeError` traceback; the mapping is now read as a one-point
  list, as the loader does, and an unknown `--point` is an error (exit code 2).
- **`run --concurrency`** (B5): `0` and negative values are refused (exit code 2).

- **Hex-encoded personal data** (B4): the `pii` detector, hence the egress guard, decodes
  hexadecimal runs (contiguous, `0x`-prefixed, or byte pairs separated by a space or a
  colon) that give printable UTF-8 text, before the hash removal of round 3b, which
  erased a hex-encoded address before any rule read it. Measured: 0 flagged out of
  20,000 random SHA-256, 20,000 SHA-1 and 20,000 UUID values; on 20,000 random hex strings
  of 6 to 64 bytes, the same 8 short values as before the change (phone-like digits).
- **Hex decoding widened after the 0.8.0 reviews** (SecOps S8-1, Tests R8-2, RevueCode
  RC-07): one control or invalid byte no longer hides the text (`hex(email + "\x01")`,
  a leading `00`, a trailing `ff`: the printable parts of a run are read); separators
  `-`, `,`, `;`, `_`, tab, line break and up to 3 characters, `0x` or `\x` before each
  byte (C arrays), an odd nibble, UTF-16 LE/BE, hex of hex, base64 of hex and a run
  inside its context (`jean@<hex domain>`) are read; `0x` followed by a hash is removed
  as an identifier (R8-5). Limits listed in `SECURITY.md` ("Hexadecimal text"). Measured
  (seeded values, `detect_pii`): 0 flagged out of 20,000 SHA-256, 20,000 SHA-1, 20,000
  MD5 and 20,000 UUID4 values; `0x` + SHA-256 0/5,000 (48/5,000 at `7b99672`); random hex
  of 8 to 64 bytes 14/20,000 and separated 16-byte values 68/5,000, the same counts as at
  `7b99672` (phone-like digits read without decoding). Scan linear: 0.82 s for
  2.4 million characters of spaced pairs.

### Changed (command line, breaking for trials without the flag)

- **`--allow-approve-all` now covers every automatic approval** (B6): `run`/`resume` refuse
  (exit code 2) a reviewer declared `type: approve_all` in the configuration, even
  `trial_only` (the starter project and the reference workflow), unless
  `--allow-approve-all`, as they already did for a reviewer missing from `humans`. In 0.7.1
  such a run approved every review with a warning and exit code 0, and the flag had no
  effect. The commands printed by `init`, the starter README and the docs pass the flag.
  The Python API is unchanged: it never refuses, and `trial_only: true` only silences its
  `AutoApprovalWarning`. Since the 0.8.0 reviews (RevueCode RC-01, Tests R8-4), the
  runtime warning, the `AutoApprovalWarning` docstring, the CLI refusal, the starter
  template, the examples, `docs/configuration.md` and `docs/migration-0.7.0.md` state
  this one contract (no more "0.8.0 will refuse it").

### Fixed (reviews of 0.8.0: Tests, RevueCode, SecOps)

- **`strands-decider` probabilities** (R8-1): a value that is not a real number in [0, 1]
  (`"0.9"`, a boolean, `None`, `NaN`, an infinity, a negative value) is a
  `ContractViolation` (the run falls back), instead of being converted by `float()` and
  routed. The 4-decimal renormalization is tested at its bounds (2 and 3 labels, inside
  and outside the band, proportions kept).
- **`strands-decider` local `model`** (RC-02, S8-2): a relative path is resolved from the
  configuration folder (router and `doctor`), not from the current directory; a path
  written `./`, `../`, `~` or absolute that is not a directory is a `ConfigError` instead
  of a Hub download of a same-named repository; a directory of the current folder no
  longer shadows a Hub repository or the default model. In Python, a relative local path
  is written `./…`.
- **`strands-decider` provenance** (RC-03, S8-5): `describe()` gives the base model named
  by the files of a local checkpoint, the pinned Qwen base for the default model only, and
  `None` for another Hub checkpoint (no more Qwen `b1485b2` for every checkpoint); the value
  does not change after loading.
- **`petri_decide.routing.clear_shared_models()`** (RC-08) also drops the Strands Decider
  engines (about 10 GB on CPU), even while a router holds them.
- **Strict supply chain mode requires the hashes for `strands-decider`** (S8-2): weights
  (`head.safetensors`, `lora/adapter_model.safetensors`) or a base model without sha256
  (`sha256: {}`, `base_sha256: {}`, another commit of the default model, a local
  directory) emit a `SupplyChainWarning`, a `ConfigError` with
  `PETRI_DECIDE_STRICT_SUPPLY_CHAIN=1`. `SECURITY.md` has a `strands-decider` supply chain
  section (S8-8).
- **`token-pii` at its default commit written explicitly** (S8-3): `revision:
  0ed0242d…` keeps the default sha256 of the files (they were silently dropped).

### From feat/token-pii (0.7.0.dev0)


Development version of 0.7.0 (not published): a built-in token-classification PII
detector, and two fixes found while integrating it. No default changes for existing
workflows.

#### Added

- **`token-pii` detector type** (`petri_decide.TokenPiiDetector`,
  [docs/routing.md](docs/routing.md#the-built-in-token-pii-detector-070)): the `pii` rules,
  then a token-classification model on `normalize_for_detection(text)`; usable in the gate
  (constraints) and protective in the egress guard, like `gliner-entities`. Default model
  `Wismut/nym-pii-multilingual` (MIT), pinned to commit
  `0ed0242d67a30ca6a83e5f118506ff1e1daf83ca` and to the sha256 of its files, checked
  before anything is loaded (`ConfigError` on a mismatch). Two backends: `onnx` (default,
  int8, onnxruntime + tokenizers, no PyTorch; extra `[token-pii]`) and `transformers`
  (safetensors only, `trust_remote_code=False`, loaded from the files downloaded at the
  pinned revision; extra `[token-pii-torch]`). One decoder for both (transformers'
  "simple" aggregation, rewritten without numpy). Options: `model`, `revision`, `backend`,
  `subfolder`, `model_file`, `sha256`, `threshold` (0.5), `min_person_words` (1, summed over
  the person spans), `flag` (`[personne]`), `labels` (model types → categories, required
  for another model), `person_label`, `threads`. Texts longer than 2,000 characters are
  read in overlapping windows (200 characters), not truncated. A model without
  `revision` raises `SupplyChainWarning` (`ConfigError` with
  `PETRI_DECIDE_STRICT_SUPPLY_CHAIN=1`). Clear errors for a missing extra, a model that is
  not a token classifier (GLiNER v1 named as such), labels the model does not produce,
  a wrong sha256, a file missing from the Hub.
- **Measured**, 1556 French texts of the PII study (360 with personal data, 1156
  without, 265 of them SecOps), `pii` rules OR model, defaults: int8 ONNX 310/360 recall
  (86.1 %), 1/265 SecOps and 20/1156 total false alarms; transformers 312/360 (86.7 %),
  1/265 and 19/1156; `gliner-entities` (Decide) on the same corpus: 282/360, 4/265,
  20/1156. Median rules + model 16 to 21 ms on a shared 8-core CPU (`gliner-entities`:
  76 ms). Re-measured with the built-in detector (`tests/test_token_pii_real.py`, marker
  `model`, skipped without the model and the corpus, which is not shipped): see below.
- **Re-measured on the installed wheel** (0.7.0.dev0, no `PYTHONPATH`, offline Hugging Face
  cache, 2026-12-05, `tests/test_token_pii_real.py`): onnx int8 310/360 recall, 1/265 SecOps
  and 20/1156 total false alarms on Python 3.11, 3.12 and 3.13, with `[token-pii]` alone
  and with both extras; transformers 312/360, 1/265, 19/1156 on the three versions; the
  same 31/40 obfuscation proofs of concept as in the study. Median detector call 18 to
  28 ms (shared CPU, indicative).
- Quality of the new module: 100 % line and branch coverage of `token_pii.py` (and of
  `egress.py`) in the 9 environments (3.11 to 3.13, without extras, `[token-pii]`, both
  extras); targeted mutation testing of `token_pii.py` (mutmut 3.9.0, Python 3.13): 915 of
  947 mutants killed, 5 timeouts, 27 survivors (equivalent, or text of an error message
  only); `pip-audit` of `[token-pii]` (20 packages) and `[token-pii-torch]` (59): no known
  vulnerability.
- `petri-decide doctor`: extras `token-pii` and `token-pii-torch`, the pins and sha256 of
  each `token-pii` detector, and its loading with `--load-models`.
- CI: `pip-audit` also audits `[token-pii]` and `[token-pii-torch]`.

#### Fixed

- **Egress guard by name only** (found while integrating): in 0.6.0 a `gliner-entities`
  detector protected the egress only when it was named `pii` or used by a constraint;
  `pii_ner: {type: gliner-entities}` declared in `routing.detectors` without a
  constraint did not check what was sent. Built-in model detectors (`gliner-entities`,
  `token-pii`) are now protective whatever their name
  (`petri_decide.execution.egress.protective_instance`).
- **`gliner-entities` on a GLiNER v1 model**: a raw `FileNotFoundError` /
  `EntryNotFoundError` from gliner2 became a `ConfigError` that names the format
  (`gliner_config.json`: GLiNER v1) and points to `token-pii` or a GLiNER2 model.

#### Known issue (dependency)

- **gliner2 2.2.0 does not pin the tokenizer**: `revision` reaches `config.json`, the
  encoder configuration and `model.safetensors`, but `gliner2/processor.py:52` calls
  `AutoTokenizer.from_pretrained(model_name)` without it, so the tokenizer comes from
  `main`. Workaround: pin a GLiNER2 model with a local path to a downloaded snapshot and
  check its files with `sha256sum` ([docs/routing.md](docs/routing.md#supply-chain-pinning-models-and-exports)).
  `token-pii` is not affected.

## 0.7.1 — 2026-12-07

Metadata only: no code or behavior change.

### Changed

- Contact address: the package metadata (authors, maintainers), `SECURITY.md`,
  `CONTRIBUTING.md` and `CODE_OF_CONDUCT.md` now give mazouni.benyamine0@gmail.com.

## 0.7.0 — 2026-12-05

Success states that mean what they say. A failure, a call blocked by the egress guard or
an empty output no longer ends on a success: read
[docs/migration-0.7.0.md](docs/migration-0.7.0.md) before upgrading.

### Added

- **`net.success`**: the success places of a net, as a list (any successful execution
  confirms them) or a mapping naming the confirming executions or business outcomes.
  `verify` proves that each one is reached only after a confirming execution succeeded,
  with no executor failure since; a human approval, a route or a plain transition never
  confirms (violation `success_unconfirmed`, with its witness).
  `VerificationReport.success_states` and a summary line state it.
- **`require_output: true`** on an executor transition: an empty output (`None`, blank
  text, empty container) is a failure, which takes `on_failure`.
- **`AutoApprovalWarning`**: an orchestrator built with an automatic reviewer
  (`approve_all`, or the implicit `default` reviewer) warns and logs, unless the
  configuration declares it a trial: `{type: approve_all, trial_only: true}`. 0.8.0 will
  refuse it.

- **Idempotent external effects**: every executor receives `task.idempotency_key`
  (`run_id:transition:n`, `n` = executions of the transition already completed in the
  run): the same on a retry after a failure and on a resumption, another one in a loop,
  never an attempt number. `Idempotent(executor, store)` keeps a receipt of each
  execution (`FileReceiptStore`: atomic synced writes, `0700`/`0600`; `ReceiptStore`
  protocol for a database; `MemoryReceiptStore`): a completed call is returned instead of
  repeated, a call left in flight by a crash or an ambiguous error raises `OutcomeUnknown`
  (`on_failure`) instead of being repeated, unless `on_unknown="retry"` for an API that
  deduplicates on the key; `NotExecuted` releases a call that did not happen. Tested with
  real processes killed before, inside and after the call, after the receipt and during
  the resumption: a payment is never executed twice. Examples `idempotency/payment.py`
  and `idempotency/send_email.py`; [docs/idempotency.md](docs/idempotency.md) states the
  remaining window and the transactional outbox. No exactly-once promise: it needs the
  external API's cooperation.

- **Output guard** (`output_guard` root key; `output_policy` and `output_schema` per
  transition): the output of every executor, local or remote, is inspected recursively
  (texts, mappings, lists, objects) before it is kept or passed on, with policies
  `block` (a failure without content), `redact` (`[redacted]` per flagged value,
  structure kept), `review` (a declared business outcome, proven) and `allow`; what
  cannot be inspected is blocked; error messages holding personal data or secrets are
  withheld from the result and the checkpoints; `output_schema` validates outputs without
  copying values into the error. In 0.6.1 an e-mail returned by an executor reached the
  result, the data of the next steps and the checkpoint. Not declared: outputs are kept
  as before, and `verify` warns. Counters `output_redacted` and `output_review`.
- **Built-in `secret` detector**: credentials in a documented format (PEM private keys,
  AWS, Google, GitHub, GitLab, Slack, Stripe keys, `sk-` API keys, JWT, `password=`...).

- **Routing evaluation** (`petri-decide evaluate CONFIG EVAL [--router ...]`,
  `petri_decide.routing.evaluate_routing`): the full gate on a labeled set with case
  families; coverage, fallback rate, wrong automatic routes, accuracy of the automatic
  routes with its 95 % lower bound, precision and recall per label, per-family results,
  confusion matrix; acceptable label lists for multi-cause requests; routers compared on
  the same set. French claims set `examples/claims/routing_eval.jsonl` (negations,
  paraphrases, typos, ambiguities, multi-label, out of scope). Measured with the keyword
  router: 3 wrong automatic routes out of 45, all on negations (docs/routing.md).

- **Private audit and checkpoint files**: `JsonlAuditSink(..., mode=0o600)` creates the
  audit file and its head owner-only and tightens an existing file on first write
  (`mode=None`: 0.6 behavior); `FileCheckpointStore(..., private=True)` makes the folder
  `0700` (an existing one is tightened) and lock files `0600`; POSIX only.
- **Hardening documented and tested**: attack matrix on a signed audit (modification,
  deletion, truncation, rollback of the file alone, wrong key: detected; rollback of the
  file **and** its head together: not detected without an exported head, pinned by a
  test); write-once storage of the head; calls of a step interrupted by a crash counted
  nowhere (tested with a real crashing process, visible in the audit); limits of the
  local lock on distributed storage; prompt-injection section in SECURITY.md.

- **Observability**: `MetricsSink` (audit sink: latency per transition, failures by
  error type, fallbacks per point and reason, flags, retries, resumes, final states,
  Prometheus text); `orch.stats` reports the saturation of the shared batch pool
  (`batch_pool_workers`, `_tasks`, `_waits`, `_wait_ms`, `_peak`); load test
  `benchmarks/load.py` (slow executors, unavailable dependency, concurrency 1 to 32),
  results in docs/production.md.

### Performance

- The built-in `pii` detector caches its result per BLAKE2b fingerprint of the text
  (4096 entries, the text is not kept; `clear_detection_cache()`): measured, it took two
  thirds of the CPU of a run because the same request text was checked for every
  executor. Claims example: 4.8 ms → 1.2 ms of CPU per run, 209 → 772 runs/s.

### Changed (breaking for code that expects the old final states)

- **Reference workflow** (`example_config()`, `petri-decide init`): new terminal places
  `failed` and `pending_review`; a request handed to a human ends on `pending_review`,
  an LLM given up and a failing `run_simple` on `failed`, never on `deployed`;
  `deployed` is a declared success state; the reviewer is a declared trial. In 0.6.1, an
  LLM that always failed ended on `deployed` with no output.
- **Claims example**: a failing payment ends on `payment_failed` (it ended on `paid`
  through the manager's automatic approval), and an over-limit claim approved by the
  manager is paid by an executor (`pay_approved`) before `paid` (0.6.1 reached `paid`
  without any payment). The manager reviews with a rule instead of `approve_all`.
- The reference workflow, its `init` variants and the claims example declare
  `output_guard: {policy: block}`.

## 0.6.1 — 2026-12-05

Patch release: the `pii` detector on text written by agents, and out-of-scope
examples in the routing calibration.

### Fixed

- **`pii` detector on text written by agents** (false alarms that blocked LLM steps
  through the egress guard):
  - the bare words `at` and `chez` stand for `@` only with evidence that an address is
    meant: an address-like local part (`.`, `_` or a digit), a domain whose dots are
    written out with a common top-level domain, or an e-mail word (`mail`, `e-mail`,
    `courriel`) in the 40 characters before. `Check the price at amazon.fr`, `compare
    les prix chez darty.com` and `at a point of sale` were read as e-mail addresses;
  - a calendar date, with or without its time, that no other digit group touches is a
    timestamp, set aside before the rules and the decodings (a date after a birth
    keyword stays a date of birth). `[2024-05-16 22:55:09] INFO …` held the phone
    `05 16 22 55 09`, and the quoted-printable decoding turned `at=2024-…` into a
    two-digit year.

  Measured on generated corpora (Faker, 1,000 texts each, `detect_pii`, no model):
  false alarms on web requests naming a site 71.8 % → 0 %, on tool log lines
  41.3 % → 0 %, on French business texts with numbers 7.0 % → 0.3 %; none on CLINC150
  (8,500), Banking77 (3,080), BFCL (200); MetaTool 0.16 % → 0.10 %. Recall unchanged on
  3,600 generated French personal data and on the in-scope types of the Presidio
  synthetic set (the texts it no longer flags only held a timestamp, plus phones in
  formats the detector does not cover, which it did not flag on their own).

- **Out-of-scope requests in the routing calibration.** A labeled example may carry
  `"label": "fallback"` (the name the control `examples` use): a request that must not
  be routed automatically. A labeled set could only hold labels of the point, so `tau`
  and the conformal thresholds were tuned without ever seeing such a request.
  - `sweep_tau` counts an out-of-scope request routed automatically as an error of the
    automatic decisions; `TauRow` gains `out_of_scope`, `out_of_scope_routed`,
    `out_of_scope_rate` and `out_of_scope_upper` (coverage stays measured on the
    labeled requests);
  - `recommend_tau(..., max_out_of_scope_rate=0.05)` and `calibrate
    --max-out-of-scope 0.05` also cap that rate (95 % Wilson upper bound by default);
  - the conformal thresholds and the temperature are fitted on the labeled requests
    only; `evaluate_gate` / `evaluate_conformal(..., out_of_scope=...)` report the share
    of out-of-scope requests routed (`ConformalReport.out_of_scope_rate`, shown by
    `calibrate --conformal --eval`);
  - a point with a real label named `fallback` keeps its meaning.

  Measured on CLINC150 (10 domains, local TF-IDF classifier, test set of 4,500 labeled
  and 1,000 out-of-scope requests, calibration with 100 out-of-scope examples): without
  them, the recommended `tau` routed 98.2 % of the out-of-scope requests; with
  `--max-out-of-scope 0.15`, 8.6 % (auto routing 83.4 %, accuracy of the automatic
  decisions 97.5 %). 150 intents, `--max-out-of-scope 0.1`: 3.7 % (85.3 % without).

- **Windows**: `JsonlAuditSink` closes its file after each event there, so the
  documented log rotation (moving the file away) works: Windows refuses to move an
  open file (`PermissionError`, WinError 32). `petri-decide init` prints the next
  commands with forward slashes on every system, as documented.
- **Test suite on Windows and macOS** (CI red on `windows-latest` and `macos-latest`):
  child processes write UTF-8 to their pipe, the examples print ASCII arrows (`->`), a
  refused local connection gets the 2 s Windows needs before being reported, and the
  linearity of `detect_pii` is checked as a time ratio instead of a 0.5 s limit.

### Changed

- `jean at exemple.fr` and `jean chez exemple.fr` (bare word, plain dot, plain name, no
  e-mail word before) are no longer flagged: they read like prose. The written-out
  forms (`jean at exemple dot com`), the bracketed ones (`jean (at) exemple.fr`),
  `arobase`, `at sign` and every form with an address-like name are still flagged
  (SECURITY.md, limits). For data that must never leave, combine `pii` with an entity
  detector (`gliner-entities`).

## 0.6.0 — 2026-12-04

Fixes every finding of the three 0.5.0 reviews (code, security, tests), then the
findings of three counter-reviews (second and third rounds, round 3b, below). Several fixes change a
default or refuse what 0.5.0 accepted, hence a minor version: read
[docs/migration-0.6.0.md](docs/migration-0.6.0.md) before upgrading; every breaking
change is listed under "Changed (breaking...)" below and has a row, with its restore
line, in the guide.

These fixes were first prepared as 0.5.1, which was never published: its notes are
merged into 0.6.0.

### Round 3b (third counter-review)

- **Strict supply-chain mode that works on an installed package** (Tests R3-4, SecOps
  R3-A, blocking): `PETRI_DECIDE_STRICT_SUPPLY_CHAIN=1` (also `true`, `yes`, `on`)
  turns `SupplyChainWarning` into a `ConfigError`; an unknown value is refused. In-process,
  `warnings.simplefilter("error", SupplyChainWarning)` does the same. The
  `-W error::petri_decide.SupplyChainWarning` form documented in the third round is
  rejected by Python for an installed package and is no longer documented (SECURITY.md,
  production.md, migration guide). Tested in subprocesses on the installed wheel,
  without `PYTHONPATH`, Python 3.11 to 3.13.
- **Opaque Python objects close the guard** (SecOps R3-B, RevueCode R3-N2): the egress
  guard reads the attributes of objects in `data`, `output` and `outputs` (`__dict__`,
  private ones, `__slots__`, dataclasses, enums, dates, UUIDs...) with cycle detection
  and a depth limit, and refuses (flag `uninspectable`, `EgressBlocked`) what it cannot
  read: an object without stored state or text of its own, an iterator or generator,
  nesting deeper than 32 levels, a failing `outgoing_text()`. The scalar items of a list
  are also checked joined (R3-N3). A cyclic value no longer crashes the run: the task
  view freezes it, the guard reads it once, and the audit reports a cyclic or too deep
  output as `output_unhashable` (`canonical` raises `TypeError`).
- **`pii` detector** (SecOps R3-C, R3-D, RevueCode R3-N1): `user@host:/path` is flagged
  again unless a technical cue makes it an SSH/SCP remote; French mobile numbers without
  their 0 (`6 47 20 93 18`, nine digits after a phone word, and in structured content
  any integer or integral float of nine digits starting with 6 or 7, or eleven starting
  with 336/337), keycap digits (U+20E3), `\u{40}` and octal `\100` escapes, spaced
  e-mails (`jean @ exemple . fr`), a NIR key after `clé`, numbers in words without
  `zéro` or with `septante`/`huitante`/`octante`/`nonante`. False alarms removed:
  UUIDs and hexadecimal hashes, 13-digit EAN barcodes, international-looking references
  whose national part starts with `00`, `ssh -p 2200 user@host`. The remaining misses
  are listed in SECURITY.md (MAC, VIN, tax number, GPS, `Né(e) en`, birthday, quoted
  local part, domain literal, emoji separators, items in separate sub-lists...).
- `from petri_decide.orchestrator import *` does not export the deprecated constants
  (they are not in `__all__`; named access still works with a `DeprecationWarning`):
  documented in the migration guide (RevueCode R3-N5).
- Tests: strict equality restored in `test_fail_closed_and_egress_text`; subprocess tests
  run the installed package (no `src` injection); boundary tests for the egress guard
  (Pydantic-like and NumPy-like objects, string `__slots__`, `isoformat`, joined scalars)
  and the `pii` detector (Corsican NIR 2A/2B, international phone length bounds, IBAN
  15/34, e-mail after an SSH remote); a deterministic test of the redirected conformal
  decision. Every measure of this round is taken on the built wheel installed in fresh
  virtual environments, without `PYTHONPATH`: 2017 passed / 1 skipped with `[onnx]`,
  1996 passed / 22 skipped without, on Python 3.11, 3.12 and 3.13; coverage 98.38 /
  98.40 / 98.41 % with `[onnx]` and 97.53 / 97.55 / 97.56 % without (3.11 / 3.12 /
  3.13), `gate.py`, `conformal.py`, `egress.py` and `detectors.py` at 100 %. Mutation
  score of `gate` and `conformal`: 91.25 % (886/971); targeted mutation of `egress` and
  `detectors`: 86.65 % (558/644). Mutation cannot run on the installed
  wheel: mutmut swaps in the mutated source through its own `mutants/` copy placed first
  on `sys.path`, so it runs on a source archive of the commit (the test checking that a
  subprocess imports the same package as the test process is deselected for that
  reason).

### Third round (second counter-review)

- **Everything an executor can send is checked** (SecOps R2-2, RevueCode RC2-1, RC2-2):
  the egress guard checks the request text, the failure summary and the task `data`,
  `output` and `outputs` for **every** executor, whatever it declares
  (`sends_to_llm = True`, its own `outgoing_text()`): a local executor's output holding
  personal data no longer reaches the next LLM executor. The values are serialized in
  full and walked one by one (`key: value` lines), so a JSON escape or a number
  serialization cannot hide them. Built-in LLM executors are checked too (over-blocking
  rather than trust; exempt them with `egress_guard: false` if their data may hold
  personal data on purpose). Limit: a datum split between the request text and the data
  is not recombined (SECURITY.md).
- `pii` detector, general mechanisms (SecOps R2-1): HTML tags and comments and address
  comments such as `(perso)` removed, CSS escapes (`\40`) decoded, punctuation
  lookalikes (Greek question mark, ideographic full stop, middle dots) read as dots,
  IBANs cut by line breaks or linking words, ISO birth dates and birth keywords in seven
  languages, numbers in words with `cent` / `mille` / `hundred` / `thousand`, digit
  groups separated by single letters. False alarms fixed: English street noun phrases
  (`5 Wall Street analyses`), `2 boulevard designs`, codes glued to two capitals (ISIN).
  Generalized rules (RevueCode): SSH/SCP remotes `user@host:path` recognized by their
  structure (no user list), country-code domains after `chez`, progressions of any
  length. **(round 3b)** The remote needs a technical cue (a `.git` path or a remote
  command on the line): `jean.dupont@exemple.fr:/contact` is flagged again (RevueCode
  R3-N1 regression); `ssh -p 2200 user@host` is no longer flagged (SecOps R3-D).
- Detector refactored (RevueCode RC2-4): split into `_pii_text` (normalization) and
  `_pii_numbers` (digit groups); radon: no function rated C or worse (was D 22 for
  `_gap_kind`, 6 functions rated C), average complexity of the detector modules B 6.77
  → A 4.48 (A 4.28 at the 0.6.0 head, after round 3b), maintainability index of
  `detectors.py` 24.79 → 53.37 at the third-round commit `4aa6678`, 49.91 at the 0.6.0
  head (round 3b added rules; radon, default options). The 53.22 cited earlier could
  not be reproduced (RevueCode R3-N4).
- Calibration context (RevueCode RC2-3): the `sha256:` pins stay out of it (their
  content is already there through the model, runtime and tokenizer fingerprints):
  pinning after a calibration, or in another case, keeps it.
- Keyless resume (SecOps R2-3): the `CheckpointIntegrityWarning` (and its log) names the
  run, says that an alteration would not be detected, and points to
  `require_audit_key=True` / `--require-audit-key`, the opt-in strict mode that refuses
  it.
- Supply chain (SecOps E3): pinning stays a warning by default (refusing would break
  every unpinned configuration, and petri-decide cannot know the right commit or
  digest); SECURITY.md states the risk level. **(round 3b)** The strict mode is the
  environment variable `PETRI_DECIDE_STRICT_SUPPLY_CHAIN=1` (an unpinned model or export
  raises `ConfigError`; an unknown value is refused), or
  `warnings.simplefilter("error", SupplyChainWarning)` in-process. The third round had
  documented `-W error::…SupplyChainWarning`, which Python ignores for an installed
  package (tested on the installed wheel, Python 3.11 to 3.13).
- A router `content_fingerprint()` that returns neither a `str` nor `None` is refused
  (`ConfigError`), and `DecisionGate.decide(content_hash=...)` requires a `str`
  (`TypeError`) (Tests T3-1).
- Documentation: the detector timing is the measured one (RevueCode RC2-5).
- Tests: one red test per finding before its fix; the five significant mutation
  survivors killed (Tests T3-1): mutation score of `gate` and `conformal` 90.48 %
  (874/966, `6aea400`, test review) → 91.14 % (885/971, after the third round, same
  method: mutmut 3.9.0, whole suite, Python 3.13 `[dev,onnx]`); strict assertions
  restored (T3-2); the skip count without onnx is the same in
  the progress line and the summary (a module-level `importorskip` became a `skipif`
  mark, T3-3); coverage 98.16 % → 98.34 % with `[onnx]` and 97.27 % → 97.47 % without
  (Python 3.13), `gate.py`, `conformal.py` and `egress.py` at 100 %.

### Second round (first counter-review)

- **Every executor is egress-guarded** (SecOps N1): Python functions and objects too,
  not only `openai` / `pydantic-ai` (a function can call a model itself). For an
  executor that is not a built-in LLM executor, the task `data` is checked as well.
  Opt-outs, all listed by `verify`: `sends_to_llm = False` on local code (the built-in
  `echo` declares it), `egress_guard: false` (now also on `python` executors),
  `egress_exempt`, `Orchestrator(egress_guard=False)`.
- Without any protective detector (no routing point, no `pii`), the egress guard uses
  the built-in `pii` detector, and `verify` says so (SecOps N5).
- `pii` detector generalized (SecOps N2): every invisible format character removed,
  circled digits, letter O for zero, `@` lookalikes, `chez` with any domain, at-sign
  forms, spaced characters, `\uXXXX` / `\xXX` / quoted-printable escapes, nested base64,
  English numbers in words, digit groups separated by anything but kept only when they
  form a regular phone grouping or a Luhn-valid card, street types abbreviated, birth
  dates with the month in letters. Counter-audit: 36/40 new variants missed → 10/40
  (0/22 in a declared format); recall on the labeled corpus 183 → 185/360.
- False alarms down (SecOps N4): one consistent separator for French phone numbers,
  dates with times and lists of numbers no longer flagged, stricter street rule, SSH
  `git@` remotes ignored. Counter-audit benign corpus: 41/265 → 0/265; author corpora
  unchanged at 0/891.
- Checkpoints (SecOps N3): `resume(force_config=, accept_unsigned=)` and CLI
  `--force-config` / `--accept-unsigned` replace `force` (deprecated alias of
  `force_config`, which no longer accepts an unsigned checkpoint); `checkpoint@1` is
  always refused with an audit key; `CheckpointIntegrityWarning` at each resume without
  key.
- Audit (SecOps F1, N6): `run_started` events are emitted in the order of their number
  and `verify_audit` refuses runs out of order (`ordered=False` for an export sorted by
  run); `JsonlAuditSink` keeps the head of each instance in `FILE.head`, and
  `verify_audit` / `audit-verify --head` report the last runs deleted.
- Audit keys (SecOps I8): the entropy estimate discounts sequences, keyboard rows,
  repeated blocks and common words; no more "-0 bits" message.
- Supply chain (SecOps E3): `SupplyChainWarning` (logged, listed by `verify`) for a
  GLiNER model without a pinned commit and for an ONNX export without the `sha256` of
  `gliner_onnx.py`.
- Calibration context (RevueCode RC-N1, RC-N2): no longer bound to the export path nor
  to the `device`, but to the export content (model SHA-256); a calibration fitted or
  loaded without context warns.
- `recommend_tau` raises `ValueError` in conservative mode for rows without `routed`
  instead of returning `None` silently (RevueCode RC-N3).
- The 11 constants removed from `petri_decide.orchestrator` and
  `petri_decide.config.loader` are importable again, with a `DeprecationWarning`
  (RevueCode RC-N4).
- `decide()` without audit key no longer exposes the plain SHA-256 of the text
  (`content_hash == ""`) (RevueCode RC-N5).
- Tests: one red test per finding before its fix; coverage 97.06 % → 97.90 % after the
  second-round fixes (RevueCode RC-N7, threshold 97 % kept), then 98.16 % with `[onnx]`
  and 97.27 % without (Python 3.13); `gate.py`, `conformal.py` and `egress.py` at 100 %.
- CI: new job `tests-base` (install without `[onnx]`, Python 3.11 and 3.13) enforcing
  95 % coverage (Tests T2-5).
- Tests: fail-closed detectors on a malformed input and the content checked by the
  egress guard are locked (Tests T2-1, T2-2); the suite can run twice in the same process
  (modules imported from a temporary directory are forgotten, T2-3); strict assertions
  restored on `describe()` and on the jobs the publication waits for (T2-6).
- `doctor` reports a `pydantic-ai` provider model without `base_url` as "key read by the
  provider itself" instead of "no key (local server localhost)".
- Mutation score of `gate` and `conformal` (mutmut 3.9.0, whole test suite, same method
  on every version): 82.20 % (522/635) on 0.5.0 → 89.85 % (841/936) after the first
  round → 90.48 % (874/966) after the second round (`6aea400`), measured by the test
  review (T2-7, T3-4).

### Changed (breaking, safety or reliability)

- **Egress guard**: before each call of an LLM executor (`openai`, `pydantic-ai`, or any
  executor with `sends_to_llm = True`; every executor since the second round), the
  protective detectors of the workflow (`pii`,
  `gliner-entities` and every detector used by a constraint) run on the exact content
  about to be sent (request text and summary of previous failures). A raised flag
  sends nothing: the execution fails with `EgressBlocked` and the net follows
  `on_failure` (without it, `RunError`). Opt out per executor with `egress_guard: false`,
  `Orchestrator(egress_exempt=[...])` or `egress_guard=False` (SecOps E1, E2, M1, M2).
- The decision gate runs the detectors on a malformed input too, and treats C1 controls
  (including NEL) and bidi overrides/isolates as a malformed input (`MalformedInput`,
  transition `error`); a detector that returns a non-boolean value is a
  `ContractViolation` (fail closed) (SecOps E1, F2, F3).
- New decision reason `conformal_redirected`: the conformal set is computed on the router
  probabilities **before** the constraints; when all of its labels are forbidden and
  redirected to one allowed label, the decision is no longer reported as a
  `conformal_singleton` (RevueCode M1).
- Conformal calibrations are written as `conformal@2` with the fingerprint of the routing
  context (`DecisionGate.routing_context`: router, model, revision, temperature, bias,
  labels...); a calibration whose context differs from the point's is refused at load.
  `conformal@1` files (0.5.0) are still read, without this check (RevueCode M2).
- Checkpoints are written as `checkpoint@2`, signed (`mac`, HMAC with a sub-key of the
  audit key, plain SHA-256 without key) with a `text_hash`; a modified checkpoint is
  refused at resumption. A 0.5.0 `checkpoint@1` is resumed only without key, with
  `accept_unsigned=True` (second round; first round: `force=True`) (SecOps M3, N3).
- Audit without key: no content fingerprint is written (`input_hash` is `"unkeyed"`,
  no `content_hash` / `output_hash` / `error_hash`): the plain SHA-256 of 0.5.0 could be
  reversed by enumeration. A warning is logged and `verify` reports it;
  `Orchestrator(require_audit_key=True)` / `--require-audit-key` refuses to start
  without key (SecOps M5, RevueCode m11).
- An audit key whose estimated entropy is below 64 bits is refused; `doctor` warns below
  128 bits (SecOps I8).
- Finished runs keep no raw data in their checkpoint by default
  (`keep_finished_data=False`; CLI `--keep-finished-data`) (SecOps F5).
- `base_url` of the `openai` executor: `http` or `https` only, plain `http` only to the
  loopback unless `allow_insecure_http: true` (SecOps F4).
- `[gliner]` extra: `transformers >= 5.10, < 6` and `gliner2 >= 2.2` (every 4.x has
  published vulnerabilities); pip-audit of the extra: 9 advisories → 0 (SecOps E3).
- Stricter Python API: `DecisionGate`, `ConformalCalibration` and `fit_conformal` validate
  their arguments (unknown mode, duplicate labels, probabilities outside [0, 1] or not
  finite, constraint and calibration labels absent from the point) and raise
  `ValueError` / `ConfigError` where 0.5.0 failed later or silently; calibration mappings
  are frozen (RevueCode M4, m1; Tests T-B2..T-B5).
- `Decision` is keyword-only (`kw_only`), with the factories `Decision.fallback()` and
  `Decision.route()`; decision reasons are a `Reason` `StrEnum`, equal to the 0.5.0
  strings (RevueCode S1, S2).
- `recommend_tau` / `calibrate --target-accuracy` require the 95 % Wilson lower bound of
  the accuracy to reach the target (`conservative=True`); `--observed-accuracy`
  (`conservative=False`) restores the 0.5.0 rule. A `tau` that routes nothing has an
  accuracy of `nan` (`null` in `--json`) instead of 0 (RevueCode S4).
- Lifecycle: the JSONL audit sink keeps its file open and the retention purge runs in a
  background thread, so an `Orchestrator` must be closed (`with Orchestrator(...) as
  orch:` or `orch.close()`), which closes its sinks, its thread pool and waits for a
  purge in progress; `orch.purge()` is synchronous. `JsonlAuditSink(fsync=...)`:
  `per_event` (default), `per_run`, `never` (RevueCode m3, m4, m5).
- Failures: in a parallel batch, the executions that really ran and the fatal failure
  (`execution_failed`, `extra.fatal`) are traced **before** `RunError`; a human policy
  that raises is traced as `execution_failed` and stops the run with `RunError`
  (RevueCode M6).
- `threads` and `serialize` of a `gliner-onnx` router are no longer part of the
  `routing_context` (they do not change the probabilities).
- Internal modules moved: the orchestrator internals are in `petri_decide._run`
  (`AuditEmitter`, `CheckpointManager`, `BatchRunner`, assembly), the configuration
  loader is split into `config.reading`, `primitives`, `points`, `net`, `actors`; private
  names (`_play`, `_implicit_reviewers`...) changed. Use the public API
  (`Orchestrator.implicit_reviewers`, `Orchestrator.stats`) (RevueCode m9, m10).
- Signed audit events carry `key_id`; `verify_audit(path, keys=[old], key=new)` and
  `audit-verify --previous-key-env` verify a file spanning a key rotation (RevueCode S6).
- **(third round)** The egress guard checks the task `data`, `output` and `outputs` for
  every executor, built-in LLM executors included (SecOps R2-2, RevueCode RC2-1).
- **(third round)** The `pii` detector flags new forms of the formats it covers (HTML
  markup, CSS escapes, punctuation lookalikes, IBANs over several lines, ISO birth dates,
  numbers with `mille`, digits separated by letters): texts that went through now raise
  `pii` (SecOps R2-1).
- **(third round)** A router `content_fingerprint()` returning neither `str` nor `None`
  raises `ConfigError`; `DecisionGate.decide(content_hash=...)` with a non-`str` raises
  `TypeError` (Tests T3-1).

### Security

- The `pii` detector normalizes its input before matching (Unicode NFKC, invisible
  characters removed, non-ASCII digits, ideographic full stops, HTML entities and URL
  encoding decoded, runs of spaces, `/` `_` `.` separators, connector words between
  digit groups, French numbers written in words, base64 chunks) and detects street
  addresses and dates of birth. On the 33 variants of the security audit, 23 reached the
  LLM with 0.5.0, 0 after the first round; 0 false alarm on 891 texts without personal data
  (SecOps C1).
- E-mail regular expression anchored: 12.4 s → 0.013 s on a 20,000-character input
  (ReDoS, SecOps M4, RevueCode C1).
- Model supply chain: `revision:` for `gliner` and `gliner-entities` (a 40-character
  commit pins the weights), `sha256:` for an ONNX export (`gliner_onnx.py`, model,
  tokenizer) checked **before** the export's code runs; `doctor` warns when they are not
  pinned; richer provenance (SecOps E3, RevueCode M2).
- Audit chained across runs (`extra.instance`, `extra.instance_seq` on `run_started`):
  `audit-verify` reports a deleted run and a run replayed from another file; since the
  second round, also runs out of order and, with the head kept next to the file, the
  last runs deleted (SecOps F1, N6).
- The interactive reviewer escapes ANSI and bidi characters before display (SecOps F2).
- CI: actions pinned by commit, hashed requirements, build and pip-audit in CI, CI on
  pushes to `main` or `master` and on every pull request, coverage gate (97 %), ruff and mypy on 3.11 and 3.13 (SecOps
  M6, F6; RevueCode m7, m8, S5; Tests T-CI).
- No `assert` left in the package (SecOps F7, RevueCode m6).

### Fixed

- Bias/temperature adjustment: no `NaN` for any accepted temperature or finite bias, and
  the gate re-checks the router contract on the adjusted probabilities (Tests T-B1).
- `fit_conformal` refuses non-finite or out-of-range probabilities; a `NaN` score counts
  as the worst; malformed calibration files raise `ValueError` (Tests T-B2..T-B5,
  RevueCode m1).
- Concurrency: one lock per router **instance** (shared routers included), routers may
  declare `thread_safe`, ONNX inferences run in parallel (`serialize: true` to opt out):
  10.3 → 43.8 inferences/s with 4 threads and `threads: 1` (RevueCode M3).
- Router, execution, hook and egress failures are logged (`petri_decide` logger: run id,
  point or transition, error type, never the content) and counted in `Orchestrator.stats`
  (RevueCode M5).
- One shared thread pool per orchestrator instead of one per batch step (RevueCode m3).
- One JSON canonicalization (`hashing.canonical_json`, `allow_nan=False`) (RevueCode m2).
- The version is read from `_version.py` only (RevueCode m7).
- Public API: `__all__` in every module, exports completed, stability policy in
  `docs/api.md` (RevueCode m12); remaining French messages translated (RevueCode S3).
- `run_many` reads its inputs lazily; `shared_examples` is linear; no discarded SHA-256
  in keyed mode (RevueCode S7).
- `OpenAICompatible` closes the HTTP error response (a socket was left open) (Tests
  T-RW).

### Tests

- 42 hypothesis property tests (14 former strict xfails now pass), tests for every fix,
  19 tests against surviving mutants of `gate` and `conformal`; `ResourceWarning` is an
  error; every `pytest.raises` of a library error checks its message; re-runnable hook
  test, quiet fake HTTP servers, no duplicated PII cases (Tests T-H, T-MUT, T-RW,
  T-RAISES, T-HOOKS, T-NOISE, T-DUP).

## 0.5.0 — 2026-10-08

What may need an action: [docs/migration-0.5.md](docs/migration-0.5.md).

### Changed (breaking, safety or reliability)

- GLiNER points: the GLiNER2 reserved markers (`(`, `)`, `[P]`, `[L]`, `[DESCRIPTION]`,
  `[EXAMPLE]`...) are refused at load time in `instruction`, label descriptions and
  few-shot example texts (GUIDE point 12). gliner2 refused them at the first request, so
  every decision went to the fallback with `router_error`; the ONNX router sent them
  verbatim into the prompt.
- GLiNER points loaded from a configuration default to `max_chars: 2000` (20000 before)
  and `verify` / `doctor` warn when a GLiNER point accepts more (GUIDE point 7): the
  model reads the whole text, which is slow (13.6 s measured at ~2,500 tokens) and less
  accurate. Restore with `max_chars: 20000`. Other routers keep 20000.

### Changed (English, no configuration switch)

- The library is now in English: error messages, warnings, `verify`, `doctor` and
  `audit-verify` reports, CLI help and output, docstrings and comments, documentation,
  README (French translation in `README.fr.md`), CONTRIBUTING, SECURITY and the code of
  conduct (Contributor Covenant 2.1, English). Machine-readable identifiers are
  unchanged: decision reasons, audit event names and fields, YAML keys, exception
  classes, exit codes, `--json` structures, and the audit verification values
  `"terminé"`/`"incomplet"` and `"mixte"`/`"inconnu"`.
- `doctor` check names are English (`audit key`, `verification`, `orchestrator`,
  `control examples`, `router <point>`, `detector <name>`, `executor <name>`): scripts
  that filter `doctor --json` by name must be updated.
- The two technical instructions that the LLM executors add to the prompt are English:
  the JSON-schema instruction of `OpenAICompatible` with `output_type`, and the
  "Previous failed attempts:" header on retries. User `instructions` are sent unchanged.
  Summaries of previous failures written in French by 0.4 are still recognized.
- `petri-decide init --template no-llm` replaces `sans-llm`, which stays accepted as an
  alias. Generated files (comments, README, LLM instruction) are English; the routing
  data of the reference workflow (labels, descriptions, keywords, examples) stays French,
  the language its measurements were made in.

### Added

- Optional per-label bias correction (GUIDE point 1): point key `bias` (inline
  `{label: offset}` or a file), `petri-decide fit-bias CONFIG TEXTS` and
  `fit_label_bias()` fit it on unlabeled texts (mean log-probability per label,
  centered); `LabelBias` reads and writes the file. Replayed on the cached scores of the
  GLiNER study, it reproduces the study's counts exactly (French names with descriptions:
  107/180 → 136/180 on the held-out fold).
- Optional temperature (GUIDE point 2): point key `temperature` (default 1.0, unchanged
  behavior), `petri-decide calibrate --fit-temperature` and `fit_temperature()` (lowest
  negative log-likelihood on a grid 0.10 to 3.00). Both adjustments keep the total mass
  of the router probabilities and are applied before detectors, constraints and
  thresholds; `DecisionGate.router_probabilities()` returns the unadjusted output and
  `adjust_probabilities()` is public. No multi-label mode: it is incompatible with the
  gate (one route per token, sum ≤ 1, conformal guarantee for one true label); see
  docs/routing.md.
- The configuration fingerprint includes the bias offsets only when a point has some, so
  the fingerprints of existing configurations do not change.
- INT8 (GUIDE point 5): `doctor` warns when a `gliner-onnx` point uses an INT8
  `model_file` (measured on the multilingual export: same best label for 35.6 % of 180
  sentences, accuracy 38.3 % instead of 59.4 %), and the router logs the warning.
  `doctor --compare-quantized` / `diagnose(compare_quantized=True)` runs the point's
  examples through the fp32 and INT8 models and reports agreement and the largest
  probability gap (error if the configured model is INT8 and they disagree).
- Built-in `gliner-entities` detector (GUIDE point 8), declared in YAML:
  `detectors: {pii_ner: {type: gliner-entities, options: {...}}}`. It flags a text when
  the `pii` rules match **or** GLiNER2 (PyTorch) finds an entity (defaults measured in the
  study: threshold 0.1, person names of at least 2 words, 8 French entity types; recall
  86.0 % for 2.3 % false alarms, against 52.7 % recall for the rules alone). Options are
  checked at load time; `backend: onnx` is refused (no entity head in the ONNX export).
  `GlinerEntitiesDetector` is public; `DecisionGate.detectors` exposes a point's
  detectors; `doctor` lists the detector and loads it with `--load-models`.

- Package logger: `logging.getLogger("petri_decide")` with a `NullHandler` only (nothing
  is printed unless the application configures logging); see
  [production](docs/production.md#logging).
- Exception aliases with the conventional `Error` suffix: `ContractViolationError`,
  `MalformedInputError`, `BudgetExceededError`. They are the same classes as
  `ContractViolation`, `MalformedInput` and `BudgetExceeded` (which stay supported), so
  either name can be raised or caught.
- GLiNER routers: `router.task` sets the task name written at the start of the prompt
  (default `route`, unchanged), so it can be measured like the instruction.
- `gliner-onnx`: `router.threads` sets onnxruntime's intra-op threads for the session
  (default: onnxruntime's, unchanged). An export runtime whose `GlinerOnnx` does not
  accept `threads` is refused at load time rather than ignored.
- GLiNER routers: `router.default_instruction`, the instruction sent when the point's
  `instruction` is empty. Defaults unchanged (`gliner`: none; `gliner-onnx`:
  `Which label fits?`); `default_instruction: ""` on `gliner-onnx` gives exactly the
  `gliner` prompt. `doctor` points out a `gliner-onnx` point relying on the historical
  default. Python API: `GlinerRouter(task=..., default_instruction=...)`,
  `GlinerOnnxRouter(threads=..., task=..., default_instruction=...)`.

### Project

- Package metadata: maintainer (Benyamine Mazouni, mazouni.benyamine0@gmail.com) and project URLs
  (repository, documentation, issues, changelog, security policy) on
  https://github.com/Benyamine511/petri-decide. README links are absolute so that they
  work on the PyPI page.
- Release workflow `.github/workflows/publish.yml`: a `v*` tag builds the wheel and the
  sdist, checks that the tag matches the package version, runs `twine check --strict`
  and a fresh-venv smoke test, then publishes on PyPI with Trusted Publishing (OpenID
  Connect, no stored token). The CI workflow is in English (jobs `quality`, `tests` on
  Linux, Windows and macOS × Python 3.11, 3.12 and 3.13, `package`).

### Internal

- The seven most complex functions (radon grades D to F: `verify_audit`, the loader's
  `_classify`, `verify_net`, `_parse_points`, `load_config`, `doctor._check_config`,
  `certain_store_conflicts`) were split into smaller units, after characterization tests
  (`tests/test_characterization_*.py`, snapshot `tests/data/characterization.json`)
  pinned their exact outputs. `GlinerOnnxRouter.__init__`, grown by the 0.5.0 options,
  was split the same way (radon C20 to B9). No behavior change.

### Fixed

- `openai` executor: when the socket timeout fired just before the total deadline, the
  error said "unreachable server" instead of "total deadline exceeded" (about one run in
  ten of the timing test under load). Both now give the deadline message.
- Tests: shared GLiNER models are cleared between tests (`tests/conftest.py`), so a fake
  model loaded by one test can no longer leak into another under pytest-xdist.
  The ONNX export runtimes loaded by another test file are also forgotten before each
  `test_gliner_options` test.

## 0.4.2 — 2026-10-08

Correctif de 0.4.1 et travail de qualité. **Aucune rupture** : API, format YAML, valeurs
par défaut, sorties de la CLI et événements d'audit inchangés
([migration](docs/migration-0.4.md#from-041-to-042) : rien à faire).

### Correction

- **Python 3.11 : `import petri_decide` échouait.** Le défaut `MappingProxyType({})` du
  champ `WorkflowConfig.detectors` (ajouté en 0.4.1) est refusé par les dataclasses de
  Python 3.11 (« mutable default … use default_factory »). Il passe par
  `field(default_factory=...)` : toujours vide et en lecture seule. Test de
  non-régression `tests/test_python311_import.py` ; suite complète verte sous 3.11, 3.12
  et 3.13.

### Qualité du code

- ruff : jeu de règles élargi et actif (bugbear, simplifications, pathlib, pylint,
  code commenté, docstrings Google, nommage, `print`…), exclusions justifiées dans
  `pyproject.toml` ; exceptions larges justifiées une à une (`noqa: BLE001 (raison)`) ;
  la CI contrôle tout le dépôt (`ruff check .`, `ruff format --check .`, blocs Python des
  pages Markdown compris).
- Docstrings : tous les paramètres de l'API publique documentés (sections `Args:`),
  exemples exécutables (doctest) sur les points d'entrée, testés par la suite ;
  méthodes internes du cœur de l'`Orchestrator` documentées pour les contributeurs.

### Documentation

- Extraits testés automatiquement (`tests/test_doc_snippets.py`) : blocs Python
  exécutés ou compilés, sessions console rejouées, lignes de commande analysées, YAML,
  liens et ancres, options de la CLI et clés de configuration présentes dans les
  références.
- Nouvelle référence de l'API générée depuis le code (`docs/api.md`,
  `scripts/gen_api_doc.py`).
- Routage et calibration GLiNER : constats mesurés (formulation des labels à mesurer
  sur ses données, INT8 à éviter avec l'export multilingue, `max_chars` bas, instruction
  à renseigner, limites du détecteur `pii`, mode `global` avec peu d'exemples).
- Corrections : options `--retention` et `--allow-approve-all` de `resume`, intertitre
  perdu (persistance), imports manquants (production) ; référence de configuration
  complétée (label, contrainte, exemple de contrôle) ; README (installation depuis les
  sources, extra `[all]` sans les routeurs GLiNER).
- Fichiers communautaires : `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`
  (Contributor Covenant 2.1, traduction française officielle).
- Métadonnées du paquet : classifieurs (console, français, Python 3 seulement,
  bibliothèque).

## 0.4.1 — 2026-10-08

Corrige quatre défauts trouvés par un benchmark réel (routage d'intention en français,
détecteur PII GLiNER, LLM Scaleway). Ce qui peut demander une action (en particulier :
**recalibrer**) : [docs/migration-0.4.md](docs/migration-0.4.md#from-040-to-041).

### Corrections

- **La calibration mesure le routeur seul.** `calibrate_conformal`, `sweep_tau`,
  `evaluate_gate` (et `petri-decide calibrate`, `--conformal`, `--eval`) utilisent les
  probabilités brutes du routeur (nouvelle méthode `DecisionGate.raw_probabilities` :
  contrat vérifié, détecteurs non exécutés, contraintes non appliquées). En 0.4.0, le
  label vrai d'un exemple signalé (`pii`…) recevait une probabilité nulle : dès que plus
  d'`alpha` des exemples étaient signalés, `qhat = 1` (seuil nul, tout au repli) — 124
  exemples signalés sur 280 dans le benchmark ; le balayage de `tau` les comptait comme
  replis ou erreurs. La garantie conforme porte sur le routeur ; les contraintes restent
  appliquées à chaque décision. Les seuils calibrés changent : **recalibrez**.

- **Détecteurs et routeurs maison déclarables dans la configuration.** Nouvelle clé
  racine `detectors` (`nom: {class: "module:Classe", options: {...}}` ou
  `nom: {callable: "module:fonction"}`) et routeur `{type: python, class, options}` : la
  CLI (`verify`, `try`, `run`, `calibrate`, `doctor`) accepte un workflow qui utilise un
  détecteur maison (0.4.0 : « détecteur(s) inconnu(s) ['pii_gliner'] »). Seul le code
  déclaré est importé, par l'import ciblé des exécutants `python` et des hooks ; un
  module de la bibliothèque standard est refusé ; un détecteur déclaré mais inutilisé
  est refusé ; un détecteur passé en Python reste prioritaire. `doctor` liste le code
  maison.

- **Mode conforme : `all_forbidden`.** Un message dont toutes les routes sont interdites
  par les contraintes actives sort avec la raison `all_forbidden` (comme en mode `tau`),
  et non plus `conformal_empty` : l'audit et le résultat distinguent un repli imposé par
  une règle d'un repli par incertitude.

- **Few-shot GLiNER explicite et identique pour `gliner` et `gliner-onnx`.** En 0.4.0,
  `gliner` injectait toujours les `examples` dans le prompt et `gliner-onnx` les ignorait
  en silence. Désormais `router.few_shot: true` (défaut `false`) les transmet aux deux
  (`GlinerOnnxRouter(examples=...)` ; parité ONNX/PyTorch mesurée à 1,5e-6). Un runtime
  ONNX qui n'accepte pas `examples` est refusé avec `few_shot: true` ; `doctor` indique
  ce que voit le modèle. Défaut `false` parce que, mesuré, injecter les exemples de
  contrôle du workflow de référence fait chuter l'exactitude (28/30 → 15/30).

### Changements visibles (par rapport à 0.4.0)

- Seuils de calibration différents sur un point qui a des contraintes : recalibrer.
- Raison `all_forbidden` au lieu de `conformal_empty` (ou `conformal_undercalibrated`)
  quand toutes les routes sont interdites en mode conforme ; transition inchangée.
- Routeur `gliner` (PyTorch) avec `examples` : plus de few-shot par défaut, probabilités
  différentes ; `few_shot: true` rétablit exactement 0.4.0. `gliner-onnx` : inchangé par
  défaut.
- Message « détecteur(s) inconnu(s) » complété (comment déclarer le détecteur).
- `import_callable` est défini dans `petri_decide._importing` (toujours importable
  depuis `petri_decide.execution` et `petri_decide.execution.builtin`).

## 0.4.0 — 2026-10-08

Version « utilisable en production » : démarrage en une commande, diagnostic, erreurs
expliquées, portabilité Windows, CI. Elle intègre aussi les corrections de sécurité et
de fiabilité préparées sous le nom 0.3.1, jamais publiée (deuxième partie ci-dessous).
Toutes les ruptures et leur migration : [docs/migration-0.4.md](docs/migration-0.4.md).

### Nouveautés

- **Mêmes noms et même `timeout` dans les deux exécutants LLM.** `OpenAICompatible` et
  `PydanticAIExecutor` acceptent `instructions`, `output_type`, `temperature`,
  `max_tokens`, `timeout`, `settings` (Python et YAML). Anciens noms conservés comme
  alias : `system`, `output_model`, `extra_body`.

- **Erreurs HTTP expliquées (401/403 clé, 404/400/422 modèle ou réglage, 429 quota,
  5xx fournisseur)** dans les deux exécutants : le message commence par `HTTP <code>`,
  donne la cause probable et quoi vérifier ; il ne contient plus le corps de la réponse
  (Pydantic AI affichait `ModelHTTPError: status_code: …, body: {…}`).

- **Routeurs GLiNER chargés à la demande et partagés.** La construction ne vérifie que
  les dépendances et les fichiers ; le modèle est chargé au premier texte routé (ou par
  `router.load()`) et partagé entre routeurs et orchestrateurs du même processus
  (`shared=False` pour une instance propre, `clear_shared_models()` pour libérer).
  `verify --no-smoke`, `doctor` et la construction d'un `Orchestrator` ne paient plus
  le chargement (≈ 24 s pour l'export ONNX multi). Un export incomplet (`model.onnx` ou
  `tokenizer.json` absent) est signalé dès la construction.

- **`calibrate --target-accuracy 0.9`** recommande le `tau` qui route le plus de demandes
  automatiquement en tenant l'exactitude visée (fonction `recommend_tau`), avec un
  avertissement sous 30 exemples routés. **`--json`** pour `calibrate` (balayage et
  conforme) et `purge`. `--eval` sans `--conformal` est signalé au lieu d'être ignoré.

- **Modèles de sortie enregistrés d'office pour la reprise.** En plus de `output_type`,
  l'annotation de retour des exécutants (`def analyser(t) -> Analyse`, `Analyse | None`,
  `list[Analyse]`…, fonctions `type: python` et objets appelables compris) autorise la
  classe dans les checkpoints : plus besoin de `checkpoint_models` dans ce cas
  (fonction `persistence.codec.executor_models`).

- Rétention automatique optionnelle : `Orchestrator(..., retention="30d")` et `petri-decide run/resume --retention 30d` purgent, après chaque run (au plus une fois par minute), les checkpoints des runs terminés plus vieux que la durée ; un échec de purge n'est qu'un `RuntimeWarning`. Nouvelle fonction `parse_duration` (`30d`, `12h`, `45m`, `3600s`, secondes, `timedelta`).

- `petri-decide doctor [CONFIG] [--json] [--load-models]` : diagnostic sans réseau ni requête LLM (Python, extras, variables de clés déclarées par le workflow — présence seulement, jamais la valeur —, `PETRI_AUDIT_KEY`, chargement, construction et preuve du workflow, export ONNX ou cache Hugging Face des modèles GLiNER) ; sortie texte lisible ou JSON, code 1 en cas d'erreur. API : `petri_decide.doctor.diagnose()`.

- Descriptions des labels du workflow de référence adaptées à GLiNER (courtes listes de noms en français : 93 % d'exactitude contre 87 % sur 30 demandes étiquetées, 80 % contre 73 % sur un jeu de contrôle de 15, export ONNX local) et commentaire sur le recalibrage de `tau` ; nouveau guide docs/calibration.md (descriptions, jeux étiquetés, `calibrate --target-accuracy`, contrôle séparé, recalibrage).

- Entrée la plus courte : `petri_decide.load(config, **options)` (équivaut à `Orchestrator(config, **options)`) et `petri_decide.example_config()` (workflow de référence fourni) ; hello world sans clé dans examples/hello.py. `__all__`, docstrings de tous les noms publics et `py.typed` vérifiés par les tests.

- `petri-decide init DOSSIER [--template sans-llm|openai|gliner] [--provider scaleway|openai|mistral|ollama]` crée un projet de départ : workflow commenté et prouvé, `requests.jsonl`, jeux de calibration disjoints (30 + 15 demandes), `.env.example` sans aucune valeur, README, `.gitignore`. `init FICHIER.yaml` et `init` sans argument gardent l'ancien comportement (fichier identique au modèle de référence).

- Exemple prêt à l'emploi avec un vrai LLM compatible OpenAI : examples/llm (workflow identique à `init --template openai --provider scaleway`, script qui s'arrête proprement sans clé grâce à `doctor`) et test réel tests/test_real_llm.py (marqueur `real`, ignoré sans `PETRI_REAL_LLM=1`).

- Intégration continue (.github/workflows/ci.yml) : ruff, format, mypy strict ; tests sur Linux, Windows, macOS × Python 3.11, 3.12, 3.13 ; build, `twine check --strict`, installation de la roue dans un venv neuf (hello world, doctor, init, verify, run) sous Linux et Windows. Classificateurs 3.13 et « OS Independent ».

### Changements de comportement (migration : docs/migration-0.4.md)

- **`PydanticAIExecutor` : échéance totale de 60 s par défaut.** Avant, aucune échéance
  (jusqu'à 600 s par requête, défaut du SDK OpenAI) ; le `timeout` ajouté par les
  corrections ex-0.3.1 (plus bas) s'appliquait à chaque requête. `timeout` est désormais, comme pour `OpenAICompatible`, l'échéance de
  tout l'appel (requêtes et outils compris) : « délai total dépassé (60 s)… ».
  Migration : `timeout=None` (YAML `timeout: null`) pour retrouver l'absence d'échéance,
  ou une valeur plus grande pour un agent à outils ; un délai par requête se règle dans
  `settings={"timeout": …}`. `OpenAICompatible` accepte aussi `timeout=None`.

- `petri-decide run` / `resume` refusent l'approbation automatique **implicite** (relecteur sans politique dans `humans`) : code 2 avec la marche à suivre. Migration : déclarer `humans: {default: {type: approve_all}}` (choix explicite, avertissement sur stderr) ou passer `--allow-approve-all` ; mieux, configurer une vraie politique. Le workflow de référence (qui déclare `approve_all`) et l'API Python sont inchangés.

- Un conflit `store` **certain** (deux exécutants d'un réseau parallèle écrivant la même clé, dont les entrées exclusives sont produites d'un coup par une même transition ou présentes dès le départ) est refusé dès le chargement (`ConfigError: store_conflict : ...`, qui nomme la transition déclenchante), y compris avec `require_verified=False` ou `load_config` seul. Avant : `VerificationError` à la construction de l'`Orchestrator` (ou rien sans vérification). Migration : clés `store` distinctes ou `net.parallel: false` ; attraper `PetriDecideError` couvre les deux cas. Les conflits dépendant du déroulement restent signalés par `verify`.

- PyYAML devient la seule dépendance du cœur : `pip install petri-decide` suffit pour `init`, `verify`, `run` sur un workflow YAML. L'extra `[yaml]` reste accepté (compatibilité 0.3) ; `doctor` vérifie PyYAML.

- `run_id` refuse les noms réservés par Windows (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`, avec ou sans extension) sur toutes les plateformes. Migration : renommer ces identifiants (cas très improbable).

### Corrections et robustesse

- HTTP 401 avec une clé passée directement (`api_key=`, sans variable) : le message dit « vérifiez la clé passée en api_key » au lieu de « la variable api_key ».

- HTTP 403 : le message évoque aussi une clé invalide (Scaleway répond 403, et non 401, à une clé invalide : constaté lors de la revalidation réelle).

- Portabilité Windows : verrou `msvcrt` sur un octet éloigné du contenu (détenteur lisible), fichier `.lock` supprimé après fermeture (Windows refuse de supprimer un fichier ouvert : les `.lock` s'accumulaient), `os.replace` retenté sur `PermissionError`, lecture/écriture UTF-8 explicite de `load_labeled` et `ConformalCalibration.save/load` (encodage par défaut cp1252 auparavant : accents corrompus), fins de ligne LF pour JSONL/JSON, CLI sans `UnicodeEncodeError` sur une sortie redirigée non UTF-8 (échappement `\uXXXX`), `.gitattributes`. Testé par simulation (faux `msvcrt`, sémantique de suppression Windows) ; pas exécuté sur un vrai Windows hors CI.

### Corrections de sécurité et de fiabilité (ex-0.3.1, jamais publiée)

Aucun changement du format de configuration ni du format de calibration, mais certaines
configurations auparavant acceptées sont refusées.

- **Contraintes appliquées ensemble (C1).** Les contraintes actives étaient appliquées
  l'une après l'autre : une contrainte pouvait rediriger de la masse vers un label
  qu'une contrainte précédente venait d'interdire (par exemple `complexe → humain` puis
  `simple → complexe` sur `pii` : un texte contenant une adresse e-mail partait au LLM),
  et avec `tau: 0` et des probabilités toutes nulles le premier label sortait même
  interdit. Désormais l'union des labels interdits est mise à zéro, la masse n'est
  transférée que vers un `redirect` non interdit (sinon elle est retirée), la sélection
  ne considère que les labels autorisés (tous interdits → repli, raison `all_forbidden`)
  et un garde-fou final envoie au repli toute décision qui désignerait un label interdit
  (raison `…+forbidden_label`).
- **Prédiction conforme sûre par défaut (C2).** En Mondrian, un label avec trop peu
  d'exemples reçoit un seuil nul : il est toujours dans l'ensemble prédit et, si
  l'ensemble se réduisait à lui, il était routé automatiquement (`conformal_singleton`),
  même interdit par une contrainte (un texte contenant un IBAN pouvait partir au LLM),
  contrairement à la documentation (« toujours inclus → repli »). Désormais les labels
  interdits sont retirés de l'ensemble prédit, tout ensemble qui contient un label
  sous-calibré part au repli (nouvelle raison `conformal_undercalibrated`) et un
  ensemble vide part au repli. Le format de calibration est inchangé.
- **`DbApiAuditSink` multi-thread (I3).** La connexion était partagée entre threads :
  avec `sqlite3.connect(...)` et `run_many(concurrency=4)`, 7 runs sur 8 échouaient
  (`ProgrammingError`). Les écritures passent désormais par un thread d'écriture dédié,
  propriétaire de la connexion ; `emit` reste synchrone et *fail-closed*, `close()`
  fonctionne depuis n'importe quel thread, une connexion inutilisable est rouverte.
- **`seq` d'audit uniques après une reprise (I2).** L'événement était émis avant la
  sauvegarde du checkpoint : après un échec de sauvegarde ou un arrêt entre les deux, la
  reprise réutilisait des `seq` déjà émis et `DbApiAuditSink` levait `IntegrityError` à
  chaque tentative (run définitivement non reprenable). Chaque checkpoint réserve
  désormais un bloc de numéros (`seq_reserved`, nouveau champ du checkpoint, format
  inchangé) et la reprise repart au-delà ; le premier checkpoint est écrit avant
  `run_started`.
- **Audit chaîné et vérifiable (I1).** Rien ne liait les événements entre eux : une
  ligne supprimée, modifiée ou déplacée passait inaperçue, et l'empreinte SHA-256 d'une
  demande courte se retrouvait par dictionnaire. Chaque événement porte désormais
  `prev_hash` et `hash` (chaînage par run, actif par défaut). Avec une clé d'audit
  (`PETRI_AUDIT_KEY` ou `audit_key=`), chaînage et empreintes de contenu (`input_hash`,
  `content_hash`, `output_hash`, `error_hash`) sont des HMAC-SHA256. Nouvelles API
  `verify_audit` / `AuditVerification` et commande `petri-decide audit-verify FICHIER`
  (suppression, modification, réordonnancement, duplication, troncature). Sans clé :
  SHA-256 simple, avec avertissement (ne protège pas d'une réécriture complète du fichier).
- **Un `run_id` ne s'exécute qu'une fois à la fois (I4).** `run` vérifiait l'absence
  de checkpoint puis démarrait : des lancements simultanés du même `run_id` exécutaient
  tous l'exécutant (5 sur 8 avec `FileCheckpointStore`). Le run est désormais réservé
  avant tout traitement : verrou de fichier du système (`<run_id>.lock`, rendu
  automatiquement si le processus meurt, donc pas de verrou orphelin) pour
  `FileCheckpointStore`, réservation en mémoire pour `MemoryCheckpointStore` et sans
  stockage. Un second lancement lève `RunLockedError` sans rien exécuter. Interface
  facultative `SupportsClaims` (`claim`/`release`) pour les stockages maison.
- **`PydanticAIExecutor` : clé relue à chaque appel, sans repli silencieux (I6).** La clé
  de `api_key_env` était lue une seule fois à la construction (rotation ignorée, contrairement
  à la documentation), ignorée sans `base_url`, et une variable absente envoyait la clé
  `"none"`. Le client est désormais construit à chaque appel avec la clé du moment ;
  `api_key_env` fonctionne aussi sans `base_url` (modèles OpenAI) ; une variable absente ou
  vide fait échouer l'appel (`ExecutionError`, message sans valeur, aucune requête).
- **Requêtes au modèle comptées même en cas d'échec, sans tentative cachée (I5 a).**
  `PydanticAIExecutor` ne comptait l'usage qu'en cas de succès (`calls` à 0 après de
  vraies requêtes en échec) et le client OpenAI gardait `max_retries=2` (jusqu'à 3
  requêtes HTTP par requête modèle). Le client est désormais créé avec `max_retries=0` et
  chaque requête HTTP envoyée est comptée ; avec un objet modèle, l'usage rapporté par
  Pydantic AI est compté aussi en cas d'échec. Nouvelle méthode `TaskView.record(n)`.
- **`net.max_calls` appliqué à l'exécution (I5 b).** La borne n'était que prouvée par
  `verify` : sans preuve exigée, après une reprise forcée ou avec un exécutant qui compte
  après coup, rien ne l'arrêtait. Chaque exécution reçoit désormais au plus le budget
  restant du run ; budget épuisé : exécutant non appelé (`BudgetExceeded`, `on_failure`) ;
  dépassement déclaré après coup : `RunError`.
- **Routeur en panne et hook en échec n'arrêtent plus le run ; `verify` signale les
  points sans `error` (I5 c).** `verify` répondait `ok` sans avertissement alors qu'une
  entrée malformée arrêtait le run (`MalformedInput`) ; un routeur hors contrat
  (`ContractViolation`) ou un hook qui lève faisaient planter le run. Désormais : nouvel
  avertissement de `verify` ; échec du routeur pendant un run → repli du point (raison
  `router_error`, `error_type`/`error_hash` dans l'audit) ; exception d'un hook → événement
  `hook_failed`, message dans `result.errors`, le run continue.
- **Garanties du README reformulées (I5 d).** « Chaque run finit dans un état final
  propre » et « bornes … boucles internes comprises » étaient formulés sans leurs
  conditions. Le README et `docs/verification.md` distinguent maintenant ce qui est
  prouvé sur le réseau, les arrêts par exception encore possibles (et ceux que `verify`
  signale), la limite des appels non comptés et celle du détecteur `pii`.
- **Vue d'exécutant profondément en lecture seule (P1).** Seule la racine de
  `task.data` était protégée : un exécutant pouvait modifier un dictionnaire ou une liste
  imbriqués (`task.data["dossier"]["montant"] = 0`) et changer l'état du run, y compris
  ce que lisait un exécutant parallèle. Les dictionnaires et listes de la vue sont
  désormais des `FrozenDict` / `FrozenList` (sous-classes de `dict` / `list` : lecture,
  `json.dumps`, `isinstance` et copie inchangés ; toute modification lève `TypeError`
  avec un message qui renvoie vers `store`), les ensembles des `frozenset`, et les autres
  objets (modèles Pydantic…) des copies propres à la vue. Coût : une copie de `data` et
  des sorties par exécution.
- **Checkpoints réversibles et sans import de code (P2, P3).** Le codage perdait des
  types (`{1: "a"}` revenait `{"1": "a"}`, un tuple revenait liste, un ensemble était
  refusé), et un checkpoint pouvait faire importer **n'importe quel module** désigné par
  le fichier (`{"__pydantic__": "module:Classe"}`), donc exécuter du code à la reprise.
  Le codage est désormais typé et réversible (`{"__petri__": "tuple" | "set" |
  "frozenset" | "dict" | "model", ...}`, un dictionnaire ordinaire reste un objet JSON),
  et un modèle n'est restauré que depuis une liste blanche : classes `output_model` /
  `output_type` des exécutants, classes de `Orchestrator(checkpoint_models=[...])`,
  classes sauvegardées par le processus. Classe inconnue : `CheckpointError` clair, sans
  import. Les checkpoints 0.3.0 restent lisibles.
- **Plus de pollution de `sys.path` (P4).** Le dossier de la configuration (exécutants
  `python`, `output_model`, `output_type`, hooks) et celui d'un export GLiNER ONNX
  restaient en tête de `sys.path` pour tout le processus : un `json.py` ou `tools.py`
  voisin pouvait masquer le vrai module ailleurs, et deux exports ONNX partageaient le
  premier `gliner_onnx` chargé. Le dossier n'est plus présent que pendant l'import
  (contexte restauré, sous verrou) ; `gliner_onnx.py` est chargé depuis son fichier sous
  un nom propre à l'export. Deux configurations avec chacune un module du même nom :
  `ConfigError` « conflit de nom ». La documentation rappelle qu'une configuration ou un
  export de modèle est du code exécuté.
- **Clés en double refusées dans les fichiers de configuration (P5).** YAML et JSON
  gardaient silencieusement la dernière occurrence d'une clé : deux transitions
  `finish` n'en faisaient qu'une, sans erreur. `ConfigError` « clé en double 'finish'
  (ligne 7, colonne 5 ; première occurrence ligne 6) » (YAML, fusion `<<` permise) ou
  « clé en double … dans un même objet JSON ». Les erreurs de syntaxe YAML/JSON indiquent
  aussi ligne et colonne.
- **`state_limit` contrôlé pendant l'énumération (P6).** Les 2^k issues d'un lot de k
  exécutants avec `on_failure` étaient toutes construites avant le contrôle : avec
  `state_limit=100` et k = 18, 262 146 états et ~4 s avant la violation (k = 22 : plusieurs
  secondes et centaines de Mo). L'énumération est paresseuse et la limite vérifiée à
  chaque successeur : arrêt immédiat, message qui désigne le lot en cause.
- **Écritures durables (P7).** `JsonlAuditSink` promettait « force l'écriture sur
  disque » mais ne faisait que `flush` : une coupure de courant pouvait perdre des
  événements déjà émis (donc un run tracé « fail-closed » sans trace). Nouveau paramètre
  `fsync` (défaut `True` : `os.fsync` à chaque événement et du dossier à la création ;
  `False` : `flush` seul, documenté). `FileCheckpointStore.save` synchronise désormais
  aussi le dossier après `os.replace` (le renommage pouvait être perdu).
- **`OpenAICompatible` : échéance totale et taille bornée (P8).** `timeout` était un
  délai par opération de socket : un serveur envoyant 5 octets toutes les 0,4 s retenait
  un appel `timeout=1` plus de 10 s (r14), et une réponse de taille quelconque était lue
  en mémoire. `timeout` est désormais une échéance totale (connexion, envoi, attente,
  lecture ; thread de travail interrompu à l'échéance), et la réponse est bornée par le
  nouveau paramètre `max_response_bytes` (défaut 10 Mio, contrôlé sur `Content-Length`
  puis pendant la lecture). Pas de délai global dans l'orchestrateur (un thread ne
  s'interrompt pas proprement) : documenté.
- **Début d'exécution tracé avant l'appel (P9).** L'exécutant tournait avant toute
  trace de son tir : si l'audit échouait sur `fired`, l'effet de bord avait eu lieu sans
  trace (r15), contrairement à « aucun traitement n'a lieu sans trace ». Nouvel
  événement `execution_started` (constante `EXECUTION_STARTED`), émis dans le thread
  principal avant chaque appel d'exécutant ou de relecteur (lot parallèle : tous les
  débuts avant le premier appel) ; s'il ne peut être écrit, rien n'est appelé. Chaînage
  (I1) et réserve de `seq` (I2, bloc porté à 5 × transitions + 4) inchangés dans leur
  principe.
- **Empreintes déterministes (P10).** `stable_hash` (et `output_hash` de l'audit)
  hachait toute valeur non JSON via `repr` : l'empreinte d'un ensemble de textes
  changeait d'un processus à l'autre, celle d'un objet contenait son adresse mémoire, un
  champ `repr=False` de dataclass était ignoré, et `{1: "a", "b": 2}` levait
  `TypeError`. Nouvelle forme canonique (`audit.hashing.canonical`) : ensembles triés,
  modèles Pydantic par `model_dump`, dataclasses par leurs champs, chemins en texte,
  clés non textuelles converties comme en JSON (collision refusée). Une valeur sans forme
  canonique lève `TypeError` ; dans un run, `output_hash` reste vide et
  `extra.output_unhashable` donne le type. Le JSON natif garde exactement son empreinte
  0.3.0 (empreintes de configuration inchangées).
- **CLI `run` : entrée `.jsonl` (P11).** Un `.jsonl` inexistant était traité comme un
  texte (un run sur la chaîne « demandes.jsonl », code 0) ; il donne désormais
  « fichier introuvable » et le code 2. L'`id` des lignes devient le `run_id` (validé
  comme un nom de checkpoint, doublons refusés avec leurs numéros de ligne) : `resume`
  retrouve une ligne par son `id`, et relancer le même fichier ne rejoue pas les runs
  déjà enregistrés.
- **Ordre d'un lot documenté, collision de `store` refusée (P12).** `concepts.md`
  annonçait des résultats appliqués « dans l'ordre de déclaration » ; c'est l'ordre du
  lot (`priority` décroissante, puis déclaration) : documentation corrigée. Deux
  exécutants d'un même lot parallèle écrivant la même clé `store` étaient acceptés (la
  valeur gardée dépendait de cet ordre) : nouvelle violation `store_conflict` de
  `verify` (avec chemin témoin), donc refus de démarrer par défaut. Des branches
  exclusives partageant une clé restent permises.
- **Détecteur `pii` élargi et plus précis (P13).** Passaient inaperçus : e-mails masqués
  (`(at)`, `[at]`, `arobase`, `[dot]`, `point`), IBAN en minuscules, NIR, `0033 6…`,
  numéros internationaux non français ; à l'inverse un IBAN à clé fausse ou un SIRET
  groupé étaient repérés. Nouvelles règles : e-mails masqués, IBAN toutes casses et
  groupements avec clé mod 97 et longueur par pays, NIR avec clé (Corse comprise),
  téléphones français (`+33`, `0033`, `(0)`) et internationaux (`+`/`00`, 8 à 15
  chiffres), SIRET groupé exclu des cartes. 31 cas positifs et 24 négatifs testés ;
  limites restantes documentées.
- **Rétention des checkpoints (P14 a).** Les checkpoints des runs terminés (texte,
  données, sorties en clair) restaient indéfiniment. Nouvelles méthodes
  `FileCheckpointStore.purge(older_than, finished_only=True)` et
  `MemoryCheckpointStore.purge(...)`, interface facultative `SupportsPurge`, et commande
  `petri-decide purge DOSSIER --older-than 30d [--all]`. Les runs en cours (verrou tenu)
  ne sont jamais supprimés ; les runs interrompus seulement sur demande explicite.
- **Données brutes non conservées après la fin d'un run (P14 b).** Nouveau paramètre
  `Orchestrator(keep_finished_data=False)` : le checkpoint final ne garde ni texte, ni
  `data`, ni sorties, ni messages d'erreur (marqueur `redacted`) ; un run interrompu
  garde ce qu'il faut pour la reprise. Défaut inchangé (`True`) pour ne pas modifier
  `resume` d'un run terminé.
- **Erreurs résumées dans le prompt de reprise (P14 c).** `task.errors` était recopié
  tel quel dans le prompt de la tentative suivante : corps brut d'une réponse d'erreur
  du serveur (PydanticAI), URL du serveur, caractères de contrôle, longueur et nombre
  illimités. Nouveau `execution.feedback.summarize_errors` utilisé par les deux
  exécutants : 3 derniers échecs, erreurs de serveur réduites à leur statut HTTP (ou
  « serveur injoignable » / « délai dépassé »), URL et caractères de contrôle retirés,
  200 caractères au plus par ligne.
- **Relecteur qui approuve tout et abandon silencieux signalés (P15).** Le relecteur
  `default` non configuré (ou configuré en `approve_all`) approuvait tout sans
  avertissement : `verify` le signale désormais (comportement inchangé, compatible). Un
  run qui finissait dans une place terminale après l'échec de la dernière exécution
  (abandon `give_up`, sortie `None`) ressemblait à un succès : nouveau champ
  `Result.warnings` (aussi dans `to_dict()`) et `extra.last_execution_failed` dans
  l'événement `run_finished`.
- **Calibration : libellés distincts, jeux disjoints, exemples comptés (P16).**
  « couverture » désignait deux mesures différentes ; le balayage de `tau` affiche
  désormais « routage auto » (et `TauRow.auto_rate`), l'évaluation conforme « couverture
  conforme (label vrai dans l'ensemble prédit) ». `calibrate --eval` avertit si des
  exemples d'évaluation figurent dans le jeu de calibration (nouvelle fonction
  `shared_examples`). Le nombre affiché est celui des exemples exploitables, avec les
  entrées malformées ignorées (nouvelle fonction `usable_count`).
- **Règles partagées au lieu de copies (P17).** La franchissabilité est définie une seule
  fois (`net.model.has_tokens`, utilisée par `Net.enabled` et par le moteur pour
  constituer les lots parallèles ; l'ancienne copie `engine._has_tokens` est supprimée).
  Le choix du seuil (`DecisionPoint.threshold(label, point_tau=None)`) et la règle
  « probabilité nulle ⇒ jamais de routage auto » (`routing.point.routes_automatically`)
  sont partagés par la porte et `sweep_tau` : le balayage mesure exactement ce que la
  porte décide (test d'équivalence sur plus de 300 cas). Comportement inchangé.
- **`OpenAICompatible` : variable de clé absente = erreur claire, sans requête (P18).**
  Avec `api_key_env` déclarée mais absente ou vide, la requête partait sans en-tête
  `Authorization` (et l'appel était compté) : le fournisseur répondait « HTTP 401 » sans
  indiquer quoi corriger. L'appel lève désormais `ExecutionError` (« variable
  d'environnement … absente ou vide … (aucune requête envoyée) »), même message que
  `PydanticAIExecutor` (fonction commune `secrets.missing_key_error`), avant tout envoi
  et sans consommer `max_calls`.
- **`OpenAICompatible` : consigne JSON séparée du prompt système (P18).** Avec `system=`
  et `output_model=`, la consigne « Réponds uniquement par un objet JSON… » était collée
  au texte de l'utilisateur (« Sois bref.Réponds… ») ; elle forme maintenant un
  paragraphe distinct (`\n\n`).
- **Réglages de génération optionnels dans les deux exécutants (P18).**
  `OpenAICompatible` accepte `max_tokens`, `extra_body` et `temperature=None` (ne pas
  envoyer la température) ; `PydanticAIExecutor` accepte `temperature`, `max_tokens`,
  `timeout` et `settings` (réglages `ModelSettings`). Le réglage
  `settings={"timeout": ...}` annoncé par la documentation n'existait pas. Les mêmes clés
  sont disponibles dans le YAML (`executors`), validées avec une `ConfigError` claire.
  Pour un modèle OpenAI ou compatible donné par son nom, un délai dépassé ou un serveur
  injoignable donne maintenant un message en français (« délai dépassé (30 s) en
  attendant le modèle », « serveur injoignable (URL) ») au lieu de « ModelAPIError:
  Request timed out. ». Défauts inchangés : rien de nouveau n'est envoyé si rien n'est
  réglé.
- **Résumé d'`audit-verify` sans ambiguïté sur la clé (P18).** Le résumé décrivait la clé
  de *vérification* et non le fichier : un audit signé HMAC vérifié sans clé
  s'affichait « ALTÉRÉ OU INVALIDE … SHA-256 (sans clé) », avec l'avertissement sur le
  chaînage sans clé. Il indique maintenant « NON AUTHENTIFIÉ (clé absente) … fichier
  signé HMAC-SHA256, signatures NON vérifiées (aucune clé fournie) » (code 1 inchangé),
  et « vérifié avec clé » / « vérifié sans clé » dans les autres cas. Nouveaux champs
  `AuditVerification.file_mode` et `key_missing` (aussi dans `--json`).
- **Extra `[gliner]` complet, dépendances manquantes expliquées (P18).** L'extra
  installait `gliner2` sans son extra `local` (ni `transformers` ni `peft`) :
  `GlinerRouter` échouait sur un `ModuleNotFoundError` brut. Il dépend désormais de
  `gliner2[local]>=2,<3` et de `transformers>=4.38,<5`. Une dépendance absente
  (`gliner` ou `gliner-onnx`) lève une `ConfigError` qui nomme le module et la commande
  `pip install "petri-decide[…]"`. `hypothesis` n'est pas ajouté aux dépendances de dev
  (aucun test ne l'utilise ; un test vérifie cette cohérence).

### Changements visibles de ces corrections (par rapport à 0.3.0)

- `load_config` refuse un `redirect` qui vise un label interdit par une contrainte du
  même point (elle-même comprise), quel que soit le drapeau de cette contrainte. Avant,
  un `redirect` présent dans son propre `forbid` était accepté et ignoré ; il est
  maintenant refusé. Voir `docs/routing.md`, section « Contraintes ».
- Une probabilité nulle ne route plus jamais automatiquement, même avec `tau: 0` (global
  ou du label) : décision `below_tau` vers le repli. Avant, avec des probabilités toutes
  nulles, l'ordre de déclaration désignait un label arbitraire. `sweep_tau` applique la
  même règle.
- Nouveaux champs `prev_hash` et `hash` dans chaque événement d'audit (fichier, SQL,
  OpenTelemetry), nouvelle clé `audit_chain` dans `provenance`, nouveaux paramètres
  `audit_key` / `audit_key_env` d'`Orchestrator`. Si `PETRI_AUDIT_KEY` est définie, les
  empreintes de l'audit (et `Decision.content_hash` du résultat) deviennent des HMAC
  (préfixe `hmac-sha256:`) ; une valeur de moins de 16 caractères est refusée au
  démarrage ; `resume` refuse une clé différente de celle du run.
- Nouvelle exception `RunLockedError` (sous-classe de `CheckpointError`) : un lancement
  simultané du même `run_id` échoue au lieu de s'exécuter en double ; `FileCheckpointStore`
  crée un fichier `<run_id>.lock` pendant le run (supprimé à la fin).
- `PydanticAIExecutor` : `api_key`/`api_key_env` avec un objet modèle ou un fournisseur
  non OpenAI lève `ConfigError` (était ignoré) ; variable de clé absente : `ExecutionError`
  à l'appel (était : clé `"none"` envoyée).
- `PydanticAIExecutor("openai:...")` sans option de clé lit `OPENAI_API_KEY` à chaque
  appel (variable absente : `ExecutionError` à l'appel au lieu de `UserError` à la
  construction) ; `result.calls` et `execution_failed.calls` incluent désormais les
  requêtes des tentatives en échec.
- `task.max_calls` vu par un exécutant peut être inférieur au `max_calls` de la transition
  quand le budget du run (`net.max_calls`) est presque épuisé (réseaux vérifiés : jamais).
- Un routeur qui lève pendant un run ne propage plus l'exception : décision `router_error`
  vers le repli (`Orchestrator.decide()` lève toujours). Un hook qui lève ne propage plus
  l'exception : nouvel événement `hook_failed` (`HOOK_FAILED`). Nouvel avertissement de
  `verify` pour un point sans transition `error`.
- Après une reprise, les `seq` d'audit peuvent sauter (jamais de doublon) ; un
  checkpoint est désormais aussi écrit avant `run_started` (une sauvegarde de plus par run).
- Nouvelles raisons de décision : `all_forbidden`, `forbidden_label` (suffixe),
  `conformal_undercalibrated`.
- Nouvelle méthode `DecisionGate.forbidden(flags)` : labels interdits pour ces drapeaux.
- Une calibration Mondrian avec un label sous-calibré (moins de `⌈(1 - α) / α⌉`
  exemples, ou seuil nul) envoie désormais au repli tout ensemble qui le contient, donc
  en pratique toutes les demandes du point ; en mode global, une calibration sur trop peu
  d'exemples envoie tout au repli, y compris pour un point à un seul label.
- `prediction_set` (décision, audit) ne contient plus de label interdit.
- `ConformalCalibration` : nouvelle propriété `undercalibrated`, nouvelle fonction
  `minimum_calibration_size(alpha)` ; un `alpha` hors de ]0, 1[ lève `ValueError` dès la
  construction (un fichier de calibration avec un tel `alpha` est refusé au chargement :
  « calibration illisible »).
- `evaluate_conformal` / `calibrate --eval` : le « routage auto » ne compte plus les
  singletons d'un label sous-calibré.
- Avertissement de `calibrate` reformulé : « il sera toujours inclus et tout ensemble
  qui le contient ira au repli ».
- Un exécutant qui modifiait une valeur imbriquée de `task.data`, `task.output` ou
  `task.outputs` échoue désormais (`TypeError`, donc `on_failure`) au lieu de modifier
  silencieusement l'état ; `copy.deepcopy(valeur)`, `dict(valeur)` ou `list(valeur)`
  donnent une copie modifiable. Un modèle Pydantic lu dans la vue est une copie.
- Checkpoints : nouveau paramètre `Orchestrator(checkpoint_models=[...])`, nouvelle
  fonction `persistence.model_registry`, paramètre `models=` de `persistence.encode` /
  `decode`. `decode` **sans registre refuse les modèles** et une classe inconnue lève
  `CheckpointError` (avant : import du module, ou `dict` si introuvable). Conséquence :
  reprendre **dans un nouveau processus** un run dont `data` contient un modèle Pydantic
  qui n'est la sortie déclarée d'aucun exécutant demande `checkpoint_models=[Classe]`
  (message d'erreur explicite). Les nouveaux checkpoints marquent tuples, ensembles et
  dictionnaires à clés non textuelles (`__petri__`) : un lecteur 0.3.0 ne les relit pas
  correctement. `Result.to_dict()` garde sa forme 0.3.0 (les ensembles y deviennent des
  listes triées au lieu de leur `repr`).
- Un module local d'une configuration qui importait un module voisin **plus tard**
  (dans une fonction) ne le trouve plus, sauf si ce voisin a déjà été importé : faites
  ces imports en tête de fichier. `GlinerOnnxRouter` sur un dossier sans `gliner_onnx.py`
  lève `ConfigError` (était `ModuleNotFoundError`), et le module n'est plus enregistré
  sous le nom global `gliner_onnx`.
- Un fichier de configuration contenant une clé en double (même objet) est refusé
  (`ConfigError`) ; il était accepté avec la dernière valeur.
- `JsonlAuditSink` fait un `fsync` par événement par défaut (plus lent sur disque lent ;
  `fsync=False` retrouve le comportement 0.3.0, désormais documenté exactement).
- `OpenAICompatible` : `timeout` borne désormais la durée **totale** de l'appel (un
  serveur lent qui finissait par répondre peut maintenant échouer) ; nouveau paramètre
  `max_response_bytes` (10 Mio) ; `timeout <= 0` ou `max_response_bytes < 1` lèvent
  `ValueError` à la construction.
- Nouvel événement d'audit `execution_started` avant chaque exécution et chaque revue
  humaine : un run produit davantage d'événements (les `seq` suivants sont décalés) ;
  les outils qui comptent les événements doivent en tenir compte.
- `stable_hash` / `AuditHasher.value` lèvent `TypeError` pour une valeur sans forme
  canonique (avant : `repr`) ; l'empreinte d'un ensemble, d'une dataclass ou d'un tuple
  imbriqué dans un objet non JSON change (elle est désormais stable). Une configuration
  passée en `dict` contenant un objet non sérialisable lève `ConfigError` au chargement
  (avant : empreinte via `repr`, différente à chaque processus, donc reprise refusée).
- `petri-decide run` : une ligne `.jsonl` avec `id` utilise cet `id` comme `run_id`
  (avant : `run_id` aléatoire) ; un `id` invalide comme nom de fichier ou en double est
  refusé (code 2) ; avec `--checkpoints`, relancer le même fichier échoue pour les runs
  déjà présents (code 1, utilisez `resume`). Un `.jsonl` inexistant : code 2.
- Nouvelle violation `store_conflict` (constante `verify.STORE_CONFLICT`) : un réseau
  où deux exécutants d'un même lot parallèle partagent une clé `store` ne démarre plus
  (`VerificationError`) ; corrigez avec des clés distinctes ou `parallel: false`.
- Détecteur `pii` : davantage de textes lèvent le drapeau (e-mails masqués, IBAN en
  minuscules, NIR, numéros internationaux) ; un IBAN dont la clé mod 97 est fausse, ou un
  SIRET groupé, ne le lèvent plus. Nouvelles fonctions `routing.detectors.iban_ok` et
  `nir_ok`.
- Nouveau paramètre `Orchestrator(keep_finished_data=...)` (défaut `True`, inchangé) ;
  avec `False`, `resume` d'un run terminé renvoie un résultat sans texte, `data`,
  sorties ni erreurs.
- Le prompt de reprise d'`OpenAICompatible` / `PydanticAIExecutor` ne contient plus que
  les 3 derniers échecs, résumés (voir `summarize_errors`).
- Nouveau champ `Result.warnings` (et clé `warnings` de `to_dict()`), nouvel
  avertissement de `verify` pour les relecteurs `approve_all`, nouveau champ de
  checkpoint `last_failure`. Le modèle `workflow.yaml` (et `examples/workflow.yaml`)
  commente `approve_all` comme réservé aux essais.
- Sortie de `petri-decide calibrate` reformulée (en-tête « routage auto », « exemples
  exploitables », « couverture conforme », avertissement de jeux non disjoints) : les
  scripts qui analysent cette sortie texte doivent être adaptés.
- `OpenAICompatible(api_key_env=...)` dont la variable est absente ou vide n'envoie plus
  de requête anonyme : un serveur local qui n'attend pas de clé doit être déclaré
  **sans** `api_key_env`.
- Première ligne du résumé d'`audit-verify` reformulée (« fichier signé HMAC-SHA256,
  vérifié avec clé », « fichier chaîné SHA-256 sans signature, vérifié sans clé »,
  « NON AUTHENTIFIÉ (clé absente) ») ; le rapport `--json` gagne `file_mode` et
  `key_missing` (champs existants inchangés).

## 0.3.0

Reconstruction complète du framework à partir de la conception 0.2, organisée par
périmètre (`net`, `verify`, `routing`, `execution`, `human`, `audit`, `persistence`,
`config`). Le format de configuration 0.2 est conservé ; vérifiez vos fichiers avec
`petri-decide verify` (les clés inconnues sont désormais refusées).

### Ajouts

- **Borne prouvée sur les appels de modèle** : `max_calls` par transition et par réseau.
  Les exécutants fournis l'appliquent (Pydantic AI : `UsageLimits(request_limit=…)`),
  les exécutants maison via `task.charge()`. La preuve couvre ainsi les boucles internes
  des agents, plus seulement la boucle externe.
- **Prédiction conforme** (`conformal`, `petri-decide calibrate --conformal`) : garantie
  de couverture statistique en remplacement de `tau`, globale ou par label (Mondrian).
- **Issues métier typées** (`outcomes` + `Outcome`) : une décision métier n'est plus
  déguisée en échec technique.
- **Fan-out parallèle** : les exécutants indépendants d'un même pas tournent en parallèle
  (`net.parallel`, activé par défaut), avec un résultat déterministe.
- **Checkpoints et reprise après crash** (`FileCheckpointStore`, `resume`), avec contrôle
  de l'empreinte de configuration.
- **Un relecteur par revue humaine** (`reviewer`, `humans`), sans approbation silencieuse
  pour un relecteur nommé sans politique.
- **Secrets** : clés jamais tracées, relues à chaque appel ; compatible avec un
  *credential broker* (aucune clé dans le processus).
- `store` : la sortie d'un exécutant est écrite dans `task.data`, lisible par un second
  point de décision (`field`).
- Audit : `input_hash` de la demande d'origine dans **chaque** événement, `content_hash`
  de ce que chaque point a routé ; destinations JSONL, SQL (DB-API) et OpenTelemetry.
- Commandes `resume` et `calibrate --conformal --eval`.

### Changements

- Les exécutants reçoivent une **vue en lecture seule** (`TaskView`). Un exécutant qui
  modifiait la tâche doit renvoyer sa sortie et déclarer `store`.
- Un exécutant qui échoue sans `on_failure` lève `RunError` ; `verify` le signale.
- L'audit est *fail-closed* : une destination en erreur interrompt le run.
