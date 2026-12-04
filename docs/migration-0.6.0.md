# Migrating to 0.6.0 (from 0.5.0, released 2026-11-28)

0.6.0 fixes the findings of the 0.5.0 code, security and test reviews. Most fixes are
invisible, but several change a default or refuse what 0.5.0 accepted, because 0.5.0 let
personal data reach a model, kept it longer than needed or reported a guarantee it did
not have; hence a minor version rather than a patch, as first planned. Each row gives
the line that restores the 0.5.0 behavior when one exists; do it only for a reason you
can defend.

The fixes came in three rounds, each followed by a counter-review. The rows marked
**(2nd round)** come from the first counter-review (SecOps N1 to N6, E3, F1, I8;
RevueCode RC-N1 to RC-N5), the rows marked **(3rd round)** from the second one (SecOps
R2-1 to R2-3, E3; RevueCode RC2-1 to RC2-5; Tests T3-1 to T3-4).

**Upgrade checklist**

1. Close your orchestrators (`with Orchestrator(...) as orch:`).
2. Set `PETRI_AUDIT_KEY` to a random key (`python -c "import secrets;
   print(secrets.token_urlsafe(32))"`): without it, the audit holds no content
   fingerprint and checkpoints are not protected against tampering.
3. Run `petri-decide verify workflow.yaml` and `petri-decide doctor workflow.yaml`: they
   list the executors left out of the egress guard, the unpinned models and exports, and
   the paths that reach an LLM through `fallback`/`error`.
4. Declare local code that reads personal data on purpose (`fn.sends_to_llm = False`),
   or exempt the executors allowed to receive it (`egress_guard: false`).
5. Re-run `petri-decide calibrate --conformal` if you use conformal prediction (the
   0.5.0 `conformal@1` files are read with a warning, without the context check).
6. Finish the 0.5.0 runs in progress with 0.5.0, or resume them without key with
   `accept_unsigned=True`.

Machine-readable identifiers are kept: decision reasons (one is added:
`conformal_redirected`), audit event names, YAML keys, exit codes. Audit files and
calibrations (`conformal@1`, with a warning) written by 0.5.0 are still read; their
checkpoints (`checkpoint@1`) only without audit key and with `accept_unsigned=True`.

## Breaking changes

| Change | Who is affected | Restore the 0.5.0 behavior |
|---|---|---|
| **Egress guard**: before each call of an executor, the protective detectors (`pii`, `gliner-entities`, every detector used by a constraint) run on the content about to be sent; a raised flag sends nothing and the execution fails with `EgressBlocked` (then `on_failure`, or `RunError` without it). **(2nd round)** It covers **every executor, Python functions and objects included** (0.6.0 first covered only `openai`/`pydantic-ai`), checks the task `data`, `output` and `outputs` for every executor, built-in LLM executors included (**3rd round**; before, only for executors that were not built-in LLM executors, and as raw JSON), and uses the built-in `pii` detector when the workflow declares no protective detector (no routing point, no `pii`) | workflows where a `fallback`/`error` transition, a second label, a hook, the error feedback or `field` sent flagged content to an executor; **function executors receiving personal data on purpose** (a CRM lookup...) | local code: `fn.sends_to_llm = False` (or the class attribute); a model allowed to read personal data: `egress_guard: false` on the executor (`openai`, `pydantic-ai`, `python`), `Orchestrator(..., egress_exempt=["name"])` or `egress_guard=False`. `verify` lists each of them |
| The detectors also run on a malformed input; C1 controls (NEL `\x85`...) and bidi overrides/isolates make the input malformed (`MalformedInput`, transition `error`); a detector returning a non-boolean raises `ContractViolation` | texts containing such characters; custom detectors returning `None` or a non-bool | none for the characters (they can disguise a text shown to a reviewer): strip them before submitting. Make detectors return `bool` |
| New reason `conformal_redirected` when every label of the conformal set is forbidden and redirected to one allowed label (0.5.0 said `conformal_singleton`) | dashboards counting `conformal_singleton` | none: 0.5.0 claimed a guarantee that did not hold. Count both reasons |
| Calibrations are written as `conformal@2` with the routing context; a calibration whose context (router, model, revision, temperature, bias, labels) differs from the point's is refused at load. **(2nd round)** The context no longer contains the export path nor the `device` (a copied export keeps its calibration) but the SHA-256 of the ONNX model; a calibration fitted or loaded without context (`conformal@1`) emits a `UserWarning` | users who changed the router, model, temperature or bias after calibrating; calibrations made with a first-round 0.6.0 build of `gliner-onnx` | re-run `petri-decide calibrate --conformal`. A `conformal@1` file is read without this check, with a warning |
| Checkpoints are `checkpoint@2`, signed (`mac`, `text_hash`); a modified checkpoint is refused at resumption. **(2nd round)** `force` is split: `force_config=True` / `--force-config` accepts a changed configuration only; `accept_unsigned=True` / `--accept-unsigned` accepts a 0.5.0 `checkpoint@1`, **only without audit key**; with a key, a `checkpoint@1` is always refused (a signed checkpoint rewritten in that format would bypass its signature). `force=True` / `--force` is a deprecated alias of `force_config` (`DeprecationWarning`). Each resume without key emits a `CheckpointIntegrityWarning` | resuming 0.5.0 runs; scripts using `resume --force`; tools that edit checkpoints | 0.5.0 runs: finish them with 0.5.0, or resume them without key with `accept_unsigned=True`; replace `force` by `force_config`; do not edit checkpoints |
| Audit without key: `input_hash` is `"unkeyed"` and no `content_hash`/`output_hash`/`error_hash` is written (warning logged, `verify` reports it); `require_audit_key=True` / `--require-audit-key` refuses to start without key | readers of these fields in unsigned audits | set `PETRI_AUDIT_KEY` (the fingerprints come back, keyed). The plain SHA-256 of 0.5.0 is not restorable: it was reversible |
| An audit key with less than 64 bits of estimated entropy is refused (`ConfigError`). **(2nd round)** The estimate discounts sequences (`abcd…`, `0123…`), keyboard rows (`azerty…`, `qwerty…`), repeated blocks and common words (`password`, `motdepasse`…) | weak or patterned keys (`"k" * 32`, `"abcdefgh-abcdefgh-abcd"`) | generate a key: `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| Finished runs keep no raw data in their checkpoint (`keep_finished_data=False`) | replay or debugging of finished runs from the store | `Orchestrator(..., keep_finished_data=True)`, CLI `--keep-finished-data` |
| `openai` executor: `base_url` must be `http(s)`, plain `http` only to the loopback | remote `http://` endpoints | on the executor: `allow_insecure_http: true` |
| `[gliner]` extra requires `transformers >= 5.10, < 6` and `gliner2 >= 2.2` | environments pinned to `transformers` 4.x | none (every 4.x has published vulnerabilities). Outputs were identical with 4.57.6 and 5.24.1 on four control texts |
| `DecisionGate`, `ConformalCalibration`, `fit_conformal` validate their arguments (unknown mode, duplicate labels, non-finite or out-of-range probabilities, unknown constraint or calibration labels) and raise `ValueError`/`ConfigError`; calibration mappings are frozen | Python code building these objects by hand with inconsistent values | fix the values; build a new calibration instead of mutating `qhat` |
| `Decision` is keyword-only (`kw_only`); use `Decision.fallback()` / `Decision.route()`. `decision.reason` values are a `Reason` `StrEnum` (equal to the 0.5.0 strings) | code building `Decision(...)` positionally; code testing `type(reason) is str` | pass the fields by name; compare with `==` |
| `recommend_tau` / `calibrate --target-accuracy` require the 95 % Wilson lower bound to reach the target; a `tau` that routes nothing has accuracy `nan` (`null` in `--json`). **(2nd round)** `TauRow` rows built by hand without `routed` (0.5.0 code) raise `ValueError` in this conservative mode instead of giving `None` (0.5.0 returned the best row, e.g. `tau` 0.5) | scripts reading the recommended `tau` or the accuracy column; code building `TauRow(tau, coverage, accuracy, fallback_rate)` | build the rows with `sweep_tau`, pass `routed=`, or `--observed-accuracy` / `recommend_tau(rows, target, conservative=False)` (0.5.0 rule) |
| The JSONL sink keeps its file open and the retention purge runs in the background: call `close()` on the orchestrator (or use `with Orchestrator(...) as orch:`) | long-lived processes and tests that never closed the orchestrator (files and threads left open, `ResourceWarning`) | none needed beyond closing; `JsonlAuditSink(path, fsync="per_event")` is the default; `orch.purge()` purges synchronously |
| A fatal failure in a parallel batch traces the executions that ran and the failure (`extra.fatal`) **before** `RunError`; a human policy that raises is traced (`execution_failed`) and stops the run with `RunError` | code catching the raw exception of a human policy | catch `RunError` (its message names the error type; the failure is in the audit) |
| `threads` and `serialize` of `gliner-onnx` are no longer in the `routing_context` | nobody (calibrations stay valid when only the threads change) | none |
| Internal modules moved: orchestrator internals in `petri_decide._run`, configuration loader split into `config.reading`, `primitives`, `points`, `net`, `actors`; private names changed (`_play`, `_implicit_reviewers`...). **(2nd round)** The 11 constants that 0.5.0 re-exported from `petri_decide.orchestrator` (`BUILTIN_DETECTORS`, `DEFAULT_REVIEWER`, `EXECUTION_FAILED`, `EXECUTION_STARTED`, `FIRED`, `HOOK_FAILED`, `HUMAN_REVIEW`) and `petri_decide.config.loader` (`DEFAULT_MAX_CHARS`, `DEFAULT_REVIEWER`, `FALLBACK`, `GLINER_MAX_CHARS`) are importable again, with a `DeprecationWarning` naming their module | code importing private names or these constants | use the public API: `Orchestrator.implicit_reviewers`, `Orchestrator.stats`, `petri_decide.config.load_config`; import the constants from the module named by the warning |
| Signed events carry `key_id`; a file spanning a key rotation needs the former keys | audits verified after a key change | `verify_audit(path, keys=[old], key=new)`, `audit-verify --previous-key-env VAR` |
| **(2nd round)** `verify_audit` refuses runs of an instance that appear out of the order of their number, and compares the file with its head (`FILE.head`, written by `JsonlAuditSink`): runs deleted at the end are an error | audits exported from SQL sorted by `run_id, seq`; audit files copied without their head (no error, a warning) | `verify_audit(rows, ordered=False)` for an export sorted by run; pass `head=` (or `--head`) for a copied file |
| **(2nd round)** `decide()` without audit key returns `content_hash == ""` (`Orchestrator.decide` gives the HMAC with a key); `DecisionGate.decide(text)` without `content_hash` gives `""` | code reading `decision.content_hash` (it was the plain, reversible SHA-256 of the text) | set an audit key; compute your own keyed fingerprint if you need one |
| **(2nd round)** A GLiNER router or detector without a 40-character commit `revision`, or an ONNX export whose `gliner_onnx.py` has no `sha256`, emits a `SupplyChainWarning` (logged, listed by `verify`) | logs and test suites that treat warnings as errors | pin them (`revision:`, `sha256:`), or filter `SupplyChainWarning`. To make it fatal instead (recommended in production): `PETRI_DECIDE_STRICT_SUPPLY_CHAIN=1`, or `warnings.simplefilter("error", SupplyChainWarning)` in the application |
| **(3rd round)** The egress guard checks the task `data`, `output` and `outputs` (serialized in full and value by value) for **every** executor, whatever it declares (`sends_to_llm = True`, its own `outgoing_text()`), built-in LLM executors (`openai`, `pydantic-ai`) included | workflows whose data or previous outputs hold personal data and reach an LLM executor on purpose; a local executor whose output holding personal data was passed to the next LLM executor | for a model allowed to read them: `egress_guard: false` on the executor, or `Orchestrator(egress_exempt=["name"])` |
| **(round 3b)** The egress guard reads the attributes of Python objects found in `data`, `output` and `outputs` (`__dict__`, private ones, `__slots__`) and refuses with the flag `uninspectable` what it cannot read (an object without stored state, an iterator or generator, nesting deeper than 32 levels, a failing `outgoing_text()`); the scalar items of a list are also checked joined by spaces | workflows passing iterators or opaque objects to a guarded executor; objects holding personal data that reached an LLM executor | convert the value to a dict, a list or a dataclass; exempt the executor (`egress_guard: false`) if it may read it |
| **(3rd round)** The `pii` detector flags new forms of the formats it covers: e-mails inside HTML tags or comments, with an address comment such as `(perso)`, CSS escapes (`\40`) or punctuation lookalikes; IBANs over several lines or cut by linking words; ISO birth dates and birth keywords in seven languages; card numbers with `mille`/`thousand`; phone digits separated by letters. Conversely, SSH/SCP remotes `user@host:path` (any user) with a technical cue (a `.git` path, or `ssh`, `scp`, `sftp`, `rsync`, `git`, `hg`, `svn` earlier on the line; round 3b), logins after `ssh`/`sftp`, and English street noun phrases are no longer flagged | texts holding such forms now raise `pii` (routing constraints, egress guard) | none for real personal data; for a legitimate technical text, exempt the executor or route the text elsewhere |
| **(3rd round)** A router whose `content_fingerprint()` returns neither a `str` nor `None` raises `ConfigError` when the routing context is computed; `DecisionGate.decide(content_hash=...)` with a non-`str` value raises `TypeError` | custom routers returning bytes or a number; Python code passing a non-string `content_hash` | return a hexadecimal `str` (or `None`); pass a `str` |
| **(3rd round)** The `sha256:` pins of a `gliner-onnx` export are no longer part of the `routing_context` (the content of the export still is) | calibrations fitted with a pinned export by a pre-release build of this version | re-run `petri-decide calibrate --conformal` |

## New options (nothing to do)

`revision:` and `sha256:` pin GLiNER models and ONNX exports (`doctor` and, since the
second round, the routers themselves warn when they are not pinned); `thread_safe` on router classes and `serialize:` on `gliner-onnx`;
`JsonlAuditSink(fsync="per_run")`; `Orchestrator.stats` and `Orchestrator.purge()`;
`wilson_lower_bound()`; `audit-verify --previous-key-env`; **(2nd round)**
`resume(force_config=, accept_unsigned=)` and `--force-config` / `--accept-unsigned`,
`audit-verify --head`, `JsonlAuditSink.head` / `head_path`, `verify_audit(head=,
ordered=)`, `egress_guard` for `python` executors, `CheckpointIntegrityWarning`,
`SupplyChainWarning`; **(3rd round)** a clearer `CheckpointIntegrityWarning` naming the
run and the strict mode (`require_audit_key=True`). See the [CHANGELOG](../CHANGELOG.md).
