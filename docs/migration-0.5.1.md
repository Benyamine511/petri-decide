# Migrating to 0.5.1 (from 0.5.0, released 2026-11-28)

0.5.1 fixes the findings of the 0.5.0 code, security and test reviews. Most fixes are
invisible, but several change a default or refuse what 0.5.0 accepted, because 0.5.0 let
personal data reach a model, kept it longer than needed or reported a guarantee it did
not have. Each row gives the line that restores the 0.5.0 behavior when one exists; do
it only for a reason you can defend.

Machine-readable identifiers are kept: decision reasons (one is added:
`conformal_redirected`), audit event names, YAML keys, exit codes. Audit files,
calibrations (`conformal@1`) and checkpoints (`checkpoint@1`) written by 0.5.0 are still
read.

## Breaking changes

| Change | Who is affected | Restore the 0.5.0 behavior |
|---|---|---|
| **Egress guard**: before each call of an LLM executor, the protective detectors (`pii`, `gliner-entities`, every detector used by a constraint) run on the content about to be sent; a raised flag sends nothing and the execution fails with `EgressBlocked` (then `on_failure`, or `RunError` without it) | workflows where a `fallback`/`error` transition, a second label, a hook, the error feedback or `field` sent flagged content to an LLM | on the executor: `egress_guard: false`; in Python `Orchestrator(..., egress_exempt=["name"])` or `egress_guard=False` |
| The detectors also run on a malformed input; C1 controls (NEL `\x85`...) and bidi overrides/isolates make the input malformed (`MalformedInput`, transition `error`); a detector returning a non-boolean raises `ContractViolation` | texts containing such characters; custom detectors returning `None` or a non-bool | none for the characters (they can disguise a text shown to a reviewer): strip them before submitting. Make detectors return `bool` |
| New reason `conformal_redirected` when every label of the conformal set is forbidden and redirected to one allowed label (0.5.0 said `conformal_singleton`) | dashboards counting `conformal_singleton` | none: 0.5.0 claimed a guarantee that did not hold. Count both reasons |
| Calibrations are written as `conformal@2` with the routing context; a calibration whose context (router, model, revision, temperature, bias, labels) differs from the point's is refused at load | users who changed the router, model, temperature or bias after calibrating | re-run `petri-decide calibrate --conformal`. A `conformal@1` file is read without this check |
| Checkpoints are `checkpoint@2`, signed (`mac`, `text_hash`); a modified checkpoint is refused at resumption. A `checkpoint@1` (0.5.0) is refused when an audit key is set | resuming 0.5.0 runs with a key; tools that edit checkpoints | `resume --force` / `orch.resume(run_id, force=True)` for 0.5.0 checkpoints; do not edit checkpoints |
| Audit without key: `input_hash` is `"unkeyed"` and no `content_hash`/`output_hash`/`error_hash` is written (warning logged, `verify` reports it); `require_audit_key=True` / `--require-audit-key` refuses to start without key | readers of these fields in unsigned audits | set `PETRI_AUDIT_KEY` (the fingerprints come back, keyed). The plain SHA-256 of 0.5.0 is not restorable: it was reversible |
| An audit key with less than 64 bits of estimated entropy is refused (`ConfigError`) | weak or patterned keys (`"k" * 32`) | generate a key: `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| Finished runs keep no raw data in their checkpoint (`keep_finished_data=False`) | replay or debugging of finished runs from the store | `Orchestrator(..., keep_finished_data=True)`, CLI `--keep-finished-data` |
| `openai` executor: `base_url` must be `http(s)`, plain `http` only to the loopback | remote `http://` endpoints | on the executor: `allow_insecure_http: true` |
| `[gliner]` extra requires `transformers >= 5.10, < 6` and `gliner2 >= 2.2` | environments pinned to `transformers` 4.x | none (every 4.x has published vulnerabilities). Outputs were identical with 4.57.6 and 5.24.1 on four control texts |
| `DecisionGate`, `ConformalCalibration`, `fit_conformal` validate their arguments (unknown mode, duplicate labels, non-finite or out-of-range probabilities, unknown constraint or calibration labels) and raise `ValueError`/`ConfigError`; calibration mappings are frozen | Python code building these objects by hand with inconsistent values | fix the values; build a new calibration instead of mutating `qhat` |
| `Decision` is keyword-only (`kw_only`); use `Decision.fallback()` / `Decision.route()`. `decision.reason` values are a `Reason` `StrEnum` (equal to the 0.5.0 strings) | code building `Decision(...)` positionally; code testing `type(reason) is str` | pass the fields by name; compare with `==` |
| `recommend_tau` / `calibrate --target-accuracy` require the 95 % Wilson lower bound to reach the target; a `tau` that routes nothing has accuracy `nan` (`null` in `--json`) | scripts reading the recommended `tau` or the accuracy column | `--observed-accuracy`, or `recommend_tau(rows, target, conservative=False)` |
| The JSONL sink keeps its file open and the retention purge runs in the background: call `close()` on the orchestrator (or use `with Orchestrator(...) as orch:`) | long-lived processes and tests that never closed the orchestrator (files and threads left open, `ResourceWarning`) | none needed beyond closing; `JsonlAuditSink(path, fsync="per_event")` is the default; `orch.purge()` purges synchronously |
| A fatal failure in a parallel batch traces the executions that ran and the failure (`extra.fatal`) **before** `RunError`; a human policy that raises is traced (`execution_failed`) and stops the run with `RunError` | code catching the raw exception of a human policy | catch `RunError` (its message names the error type; the failure is in the audit) |
| `threads` and `serialize` of `gliner-onnx` are no longer in the `routing_context` | nobody (calibrations stay valid when only the threads change) | none |
| Internal modules moved: orchestrator internals in `petri_decide._run`, configuration loader split into `config.reading`, `primitives`, `points`, `net`, `actors`; private names changed (`_play`, `_implicit_reviewers`...) | code importing private names | use the public API: `Orchestrator.implicit_reviewers`, `Orchestrator.stats`, `petri_decide.config.load_config` |
| Signed events carry `key_id`; a file spanning a key rotation needs the former keys | audits verified after a key change | `verify_audit(path, keys=[old], key=new)`, `audit-verify --previous-key-env VAR` |

## New options (nothing to do)

`revision:` and `sha256:` pin GLiNER models and ONNX exports (`doctor` warns when they
are not pinned); `thread_safe` on router classes and `serialize:` on `gliner-onnx`;
`JsonlAuditSink(fsync="per_run")`; `Orchestrator.stats` and `Orchestrator.purge()`;
`wilson_lower_bound()`; `audit-verify --previous-key-env`. See the
[CHANGELOG](../CHANGELOG.md).
