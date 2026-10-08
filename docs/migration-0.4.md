# Migrating to 0.4

Three steps: from 0.4.1 to 0.4.2 and from 0.4.0 to 0.4.1 (fixes), then, if you come from
0.3.0, from 0.3.0 to 0.4.0. To go on to 0.5, see [Migrating to 0.5](migration-0.5.md).

## From 0.4.1 to 0.4.2

**No breaking change, no action required.** 0.4.2 fixes the import on Python 3.11
(`import petri_decide` failed in 0.4.1 with "mutable default … for field detectors"); on
3.12 and 3.13 the behavior is identical. API, YAML format, default values, CLI outputs and
audit events are unchanged: the rest of the release is about code quality and
documentation. Calibrations and checkpoints from 0.4.1 remain valid.

## From 0.4.0 to 0.4.1

0.4.1 fixes four defects found by a real benchmark. Python API kept (only arguments and
keys were added). What may require an action:

| Change | What to do |
|---|---|
| Calibration (`calibrate`, `--conformal`, `--eval`, `calibrate_conformal`, `sweep_tau`, `evaluate_gate`) measures the **router alone**: detectors and constraints are no longer applied to the labeled examples | **recalibrate**: run `petri-decide calibrate … --conformal` again (and the `tau` sweep) on a point that has `constraints`; the thresholds change (a file calibrated with 0.4.0 could have `qhat = 1`, hence everything to the fallback). Without constraints, the results are identical |
| Conformal mode: a message whose routes are **all** forbidden comes out with the reason `all_forbidden` (as in `tau` mode), no longer `conformal_empty` (nor `conformal_undercalibrated`); the transition (fallback) does not change | if your dashboards or audit queries count `conformal_empty`, add `all_forbidden` (a fallback imposed by a rule, not by uncertainty) |
| Explicit GLiNER few-shot: the `examples` are no longer injected into the prompt of the `gliner` router (PyTorch) unless `router.few_shot: true`; `gliner-onnx` also passes them with `few_shot: true` (it silently ignored them) | `gliner` router with `examples`: the probabilities change, **recalibrate** (or set `few_shot: true` to keep exactly the 0.4.0 behavior); `gliner-onnx`: nothing (default behavior unchanged); an ONNX runtime without `examples` + `few_shot: true` is refused |
| New root key `detectors` and router `type: python`: a custom detector or router is declared in the YAML (the CLI accepts it) | nothing; to use a custom detector with the CLI, declare it (`detectors: {name: {class: "module:Class", options: {...}}}`) |

## From 0.3.0 to 0.4.0

0.4.0 gathers the fixes of 0.3.1 (never published) and the "ease of use" phase. The
public Python API is kept: no name was removed, the old setting names remain aliases. The
changes below may nevertheless modify the behavior of an existing project; each one has a
migration path. The details are in the [CHANGELOG](../CHANGELOG.md).

## In short

1. `pip install -U petri-decide` (PyYAML is now installed automatically).
2. `petri-decide doctor workflow.yaml` then `petri-decide verify workflow.yaml`.
3. Read the sections below that concern you.

## Installation

| Change | What to do |
|---|---|
| PyYAML becomes a core dependency | nothing; the `[yaml]` extra is still accepted |

## Configuration

| Change | What to do |
|---|---|
| Duplicate key in a YAML/JSON file → `ConfigError` (was: last value kept) | delete the duplicate (the message gives the lines) |
| `redirect` to a label forbidden by a constraint of the point → `ConfigError` | choose an allowed `redirect` |
| `store` conflict (two executors of the same parallel batch, same key): `VerificationError` at startup; refused **at load time** (`ConfigError`) when it is certain | distinct `store` keys or `net.parallel: false`; catching `PetriDecideError` covers both |
| Setting name **and** its alias given together (`instructions` + `system`…) → `ConfigError` | keep only one (preferably the new name) |
| `dict` configuration containing a non-serializable object → `ConfigError` | only put JSON/YAML values in it |
| Local module imported late (inside a function) from a configuration module | do the imports at the top of the file |

## LLM executors

| Change | What to do |
|---|---|
| `PydanticAIExecutor`: `timeout` = **total** deadline of the call, **60 s by default** (before: none) | `timeout=None` (YAML `timeout: null`) for the old behavior, or a larger value; per-request deadline: `settings={"timeout": …}` |
| `OpenAICompatible`: `timeout` (60 s) bounds the **total** duration (before: per socket operation); response limited to 10 MiB | increase `timeout` for a slow model; `max_response_bytes=` if needed; `timeout=None` accepted |
| `api_key_env` variable missing or empty → `ExecutionError` before anything is sent (before: anonymous request, or key `"none"` for Pydantic AI) | set the variable; a local server without a key is declared **without** `api_key_env` |
| `PydanticAIExecutor`: `api_key`/`api_key_env` with a non-OpenAI provider → `ConfigError` | let the provider read its own variable |
| No more hidden retry of the OpenAI SDK (`max_retries=0`); all requests counted in `calls` | handle retries through the net (`on_failure`, budgeted retry) |
| HTTP error messages rewritten (`HTTP 401 from …: …`), without the response body | adapt the scripts that parsed the old text |
| Common names: `instructions`, `output_type`, `settings` (old: `system`, `output_model`, `extra_body`) | none (aliases kept); prefer the new names |

## Execution and routing

| Change | What to do |
|---|---|
| `task.data`, `task.output`, `task.outputs` deeply read-only (`TypeError`) | copy (`copy.deepcopy`, `dict(...)`) before modifying; write through `store` |
| Router that raises during a run → fallback (`router_error`); hook that raises → `hook_failed`, the run goes on | nothing; monitor these reasons in the audit |
| Zero probability never routed automatically, even with `tau: 0` | nothing |
| Conformal prediction: under-calibrated or forbidden label → fallback | recalibrate with enough examples (`calibrate --conformal`) |
| `net.max_calls` also enforced at run time (`BudgetExceeded`) | nothing for a verified net |
| Broader `pii` detector (more texts flagged) | check your constraints on your data |

## Checkpoints and resumption

| Change | What to do |
|---|---|
| A Pydantic model is only restored from an allow list (no more arbitrary import) | nothing if the class is the output of an executor (`output_type` **or return annotation**, new in 0.4); otherwise `Orchestrator(checkpoint_models=[Class])` |
| New `__petri__` markers (tuples, sets…): a 0.3.0 reader does not read a 0.4 checkpoint | do not go back with checkpoints in progress; 0.3.0 checkpoints remain readable |
| A single active run per `run_id` (`RunLockedError`); `<run_id>.lock` file during the run | nothing; do not start the same `run_id` twice |
| `run_id` refuses `CON`, `NUL`, `COM1`… (names reserved by Windows) | rename these identifiers |

## Audit

| Change | What to do |
|---|---|
| New fields `prev_hash`, `hash`; HMAC if `PETRI_AUDIT_KEY` (at least 16 characters) | add the columns to your SQL table; verify with `audit-verify` |
| New events `execution_started`, `hook_failed`; shifted `seq`, gaps possible after resumption | adapt the tools that count events |
| `JsonlAuditSink` syncs each line (`fsync`) | `fsync=False` for the old behavior |
| `resume` refuses an audit key different from the run's | keep the same key during the life of a run |

## Command line

| Change | What to do |
|---|---|
| `run`/`resume` refuse **implicit** automatic approval (reviewer missing from `humans`) | configure a real policy, or declare `humans: {default: {type: approve_all}}`, or `--allow-approve-all` |
| `run`: the `id` of a `.jsonl` line becomes the `run_id`; missing `.jsonl` → exit code 2 | use `resume` for an `id` already recorded |
| Outputs of `calibrate` and `audit-verify` reworded | prefer `--json` in scripts |
| `init FOLDER` creates a project; `init` and `init FILE.yaml` unchanged | nothing |
