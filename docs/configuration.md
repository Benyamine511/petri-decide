# Configuration reference

Formats: Python `dict`, `.json`, `.yaml`/`.yml` (PyYAML is installed with the core since
0.4). Any inconsistency raises `ConfigError` at load time with the path of the faulty key.
**Unknown keys are refused.** **A key present twice in the same object is refused** (YAML:
with the line and column of both occurrences; the YAML merge `<<` is still allowed):
without this check, the second would silently overwrite the first (two transitions with
the same name would become one). Relative paths are resolved from the folder of the file.

Commented example: [`examples/workflow.yaml`](../examples/workflow.yaml).

## Root

| Key | Description |
|---|---|
| `name`, `description`, `version` | informative |
| `net` | the net (required) |
| `routing` | one decision point (object) or several (list) |
| `executors` | `name: {type, ...}` |
| `humans` | `reviewer: {type, ...}`; `human` (a single object) = reviewer `default` |
| `profile` | `default` (default) or `production-strict`: refuse to start with a disabled or weak protection ([Production](production.md#the-production-strict-profile)) |
| `strict_exceptions` | `{check: justification}`: named, justified exceptions to `production-strict` (recorded in the provenance and the audit) |
| `detectors` | custom detectors: `name: {class: "module:Class", options: {...}}` or `name: {callable: "module:function"}`; built-in types: `name: {type: gliner-entities, options: {...}}` (0.5.0, [details](routing.md#the-built-in-gliner-entities-detector-050)) and `name: {type: token-pii, options: {...}}` (0.7.0, [details](routing.md#the-built-in-token-pii-detector-070)); each must be used by a point ([details](routing.md#custom-detectors)) |

## `net`

| Key | Default | Description |
|---|---|---|
| `places` | — | list of places (unique identifiers) |
| `initial` | `{}` | initial marking, e.g. `{request: 1, budget_llm: 2}` |
| `terminal` | — | final places; they cannot be consumed |
| `budgets` | `[]` | `[{pool, used}]`: invariant `pool + used` constant, proven |
| `max_fires` | `30` | safeguard; `verify` proves that it is never reached |
| `max_calls` | none | bound on the model calls of a run, proven by `verify` |
| `parallel` | `true` | independent executors of the same step run in parallel |
| `transitions` | — | `name: {...}`; declaration order breaks ties |
| `success` | none | success places (0.7.0): a list (any successful execution confirms them) or `{place: [transitions]}` naming the executions or business outcomes that confirm each one; `verify` proves that a success place is reached only after a confirming execution, with no executor failure since. A human approval never confirms |

### Transition

| Key | Description |
|---|---|
| `pre`, `post` | tokens consumed / produced (`{place: weight}`, weight ≥ 1); `pre` not empty |
| `priority` | integer, greater = chosen first (default 0) |
| `hook` | called after firing: built-in (`normalize_whitespace`), passed in Python, or `module:function`. If it raises, the run goes on: audit event `hook_failed` (type and fingerprint of the error) and a message in `result.errors` |
| `executor` | name of an executor → `execute` transition |
| `max_calls` | model calls allowed per execution (default 1; 0 for pure code) |
| `store` | key of `task.data` where the output is written |
| `require_output` | `true`: an empty output (`None`, blank text, empty container) is a failure, which takes `on_failure` (0.7.0; executor transitions only) |
| `output_policy` | output guard policy of this execution, overriding `output_guard.policy`: `allow`, `redact`, `block` or `review` (0.7.0) |
| `output_schema` | `module:Name`: a Pydantic model, or a callable returning `False` or raising, that the output must satisfy; otherwise a failure (`on_failure`) naming the fields, not their values (0.7.0) |
| `on_failure` | outcome fired if the executor fails (same `pre` required) |
| `outcomes` | `{name: transition}`: typed business outcomes (same `pre` required) |
| `human` | `approve` or `reject`; exactly one pair per `pre` and reviewer is needed |
| `reviewer` | reviewer of the review (default `default`) |

## `output_guard` (0.7.0)

Inspection of what the executors return, before it is kept (result, data of the next
steps, checkpoint) or passed on; every executor, local or remote. Not declared: outputs
are kept as returned (`verify` warns). See [Executors](executors.md#output-guard).

| Key | Default | Description |
|---|---|---|
| `policy` | `block` | `block` (a failure without content, `on_failure`), `redact` (each flagged value replaced by `[redacted]`, structure kept), `review` (the business outcome `review_outcome`, which each guarded execution must declare in `outcomes`), `allow` |
| `detectors` | `[pii, secret]` | detectors run on the outputs: built-in (`pii`, `secret`), declared in `detectors`, or given in Python |
| `review_outcome` | `review` | business outcome fired by the `review` policy |

## `routing` (decision point)

| Key | Default | Description |
|---|---|---|
| `name` | `route` | name of the point (unique) |
| `source` | `request` | place where the decision is taken (only one per point) |
| `field` | none | the router reads `task.data[field]` instead of the text |
| `labels` | — | `name: {transition, description, keywords, tau}` |
| `fallback` | — | fallback route; its `pre` must be exactly `{source: 1}` |
| `error` | none | route for malformed inputs (otherwise `MalformedInput`); same rule |
| `tau` | `0.75` | confidence threshold in [0, 1] |
| `conformal` | none | conformal calibration file (replaces `tau`) |
| `instruction` | `""` | question asked to the classifier |
| `detectors` | `[pii]` | flags computed on the input: built-in `pii`, or a detector declared in the root key `detectors` |
| `constraints` | `[]` | `{when, forbid, redirect}`; `redirect` may not target a label forbidden by a constraint of the point ([details](routing.md#constraints)) |
| `router` | `{type: keyword}` | `keyword`, `strands-decider` (0.8.0, recommended model router), `gliner` / `gliner-onnx` (legacy) or `python` + parameters |
| `examples` | `[]` | `{text, expect}` (label or `fallback`): checks run by `verify`; GLiNER few-shot only with `router.few_shot: true` |
| `whitespace_is_corruption` | `false` | multiple spaces = corrupted input (prose only) |
| `max_chars` | `20000` (`2000` for a `gliner` / `gliner-onnx` point, 0.5.0) | beyond it, the input is malformed; `verify` warns when a GLiNER point accepts more than 2000 |
| `temperature` | `1.0` | 0.5.0, opt-in: `T` in ]0, 100] applied to the router probabilities (`< 1` sharpens); see [Calibration](calibration.md#optional-per-label-bias-and-temperature-050) |
| `bias` | none | 0.5.0, opt-in: per-label offsets, inline `{label: number}` (every label) or a file written by `petri-decide fit-bias` |

Each route must consume exactly 1 token of the source. A route belongs to a single point.
The characters `(` and `)` are forbidden in label names and descriptions (reserved by
GLiNER2). For a GLiNER point (0.5.0), the instruction, the label descriptions and the
few-shot example texts may not contain any GLiNER2 reserved marker (`(`, `)`, `[P]`,
`[L]`, `[C]`, `[E]`, `[R]`, `[DESCRIPTION]`, `[EXAMPLE]`, `[OUTPUT]`). For a GLiNER
router, `instruction` and `max_chars` have a measured effect on quality and latency: see
[Tuning a GLiNER router](routing.md#tuning-a-gliner-router-what-you-need-to-know).

### Label (`labels.<name>`)

| Key | Default | Description |
|---|---|---|
| `transition` | — | route fired when this label is chosen (required, existing transition) |
| `description` | `""` | text read by the GLiNER routers (see the [Calibration guide](calibration.md)) |
| `keywords` | `[]` | keywords of the `keyword` router: word prefixes, case-insensitive |
| `tau` | `tau` of the point | threshold specific to this label, in [0, 1] |

### Constraint (`constraints[i]`)

| Key | Description |
|---|---|
| `when` | flag that activates the constraint: a name from the `detectors` list of the point (required) |
| `forbid` | non-empty list of labels of the point, forbidden when the flag is raised |
| `redirect` | label that receives the probability of the forbidden labels (optional; may not target a label forbidden by a constraint of the point) |

### Control example (`examples[i]`)

| Key | Description |
|---|---|
| `text` | text of the request |
| `expect` | expected label, or `fallback` if the request must go to the fallback |

### Routers

| `type` | Parameters |
|---|---|
| `keyword` | `prior`, `weight` (3.0), `ambiguity`, `ambiguity_temperature` (2.0) |
| `strands-decider` | 0.8.0, [details](routing.md#the-strands-decider-router-080): `model` (`StrandsAgents/strands-decider-2B-qwen3.5-v1-2610`, or a local checkpoint directory), `revision` (the default model: its pinned commit; a 40-character commit pins a Hub model, otherwise `SupplyChainWarning`), `sha256` (`{file: sha256}` checked before loading; the default model: the release's `MANIFEST.sha256`), `base_sha256` (`{file: sha256}` of the base model `Qwen/Qwen3.5-2B-Base` at the revision named by the checkpoint; the default model: pinned; `{}`: not checked), `device` (`cpu`, `cuda`, `mps`), `threads` (PyTorch default), `default_instruction` (sent when the point has no `instruction`) |
| `gliner` | legacy since 0.8.0; `model` (`fastino/GLiNER2.5-multi-Decide`), `revision` (none; a 40-character commit pins the model), `device` (`cpu`), `threads`, `few_shot` (`false`), `task` (`route`), `default_instruction` (`""`: none) |
| `gliner-onnx` | legacy since 0.8.0; `export_dir` (required), `model_file` (`model.onnx`), `few_shot` (`false`), `threads` (onnxruntime default), `task` (`route`), `default_instruction` (`Which label fits?`; `""`: none, like `gliner`), `sha256` (`{file: sha256}` for `gliner_onnx.py`, the model file, `tokenizer.json`; checked before the export's code runs), `serialize` (`false`: parallel inferences, `InferenceSession.run` being thread-safe; `true` for a runtime that is not, 0.6.0) |
| `python` | `class` (required, `"module:Class"`, outside the standard library), `options` (keyword arguments); the instance must have `probabilities(text, labels, instruction)` |

## `executors`

| `type` | Parameters |
|---|---|
| `echo` | — |
| `python` | `callable: "module:function"` (the folder of the configuration is importable), `egress_guard` (default `true`; second round of 0.6.0) |
| `openai` | `model`, `base_url`, `api_key_env`, `instructions`, `output_type` (`module:Class`), `temperature`, `max_tokens`, `timeout` (60 s, total), `settings`, `json_mode`, `headers`, `egress_guard` (default `true`), `allow_insecure_http` (default `false`: `base_url` must be `https`, or `http` to the loopback); aliases: `system`, `output_model`, `extra_body` |
| `pydantic-ai` | same keys as `openai` (except `json_mode`, `headers`); aliases: `system`, `output_model` |

Executors passed in Python (`Orchestrator(executors=...)`) replace those of the
configuration. An executor that is passed but not referenced is an error (typo).

**Egress guard (0.6.0).** Before each call of **any executor** (built-in `openai` and
`pydantic-ai`, and since the second round of 0.6.0 Python functions and objects too, which
may call a model themselves), the orchestrator runs the protective detectors of the
workflow (`pii`, every `gliner-entities` and `token-pii` detector whatever its name, and every detector used by a constraint; the
built-in `pii` detector when the workflow declares none, for instance without any
routing point) on the exact content about to be sent: request text, the summary of the
previous failures, and the task `data`, `output` and `outputs` (serialized in full and
value by value; the attributes of Python objects are read, and an object the guard cannot
read, such as an iterator, blocks with the flag `uninspectable`: round 3b; a content longer than `EGRESS_MAX_CHARS` = 200 000 characters, `data` included, blocks with the flag `too_long` without running the detectors: 0.8.1, the `max_chars` of a point only bounds the routed text), for every executor, built-in LLM executors included (third round of
0.6.0: a built-in LLM executor that only sends the text is over-blocked rather than
trusted; exempt it if its data may contain personal data on purpose). If a flag is raised, nothing is sent: the execution fails with
`EgressBlocked` and the net follows `on_failure` (without `on_failure`, the run stops
with `RunError`). This closes the paths the labels do not cover: `fallback`/`error`
transitions, a second label on the same transition, hooks that rewrite the text, data
re-injected by an error message, the `field` option, a resumed checkpoint.

Left out of the guard, and listed by `verify`:

- an executor that declares `sends_to_llm = False` (local code that never sends its input
  to a model; the built-in `echo`, which is not listed); a function can carry the
  attribute (`lookup.sends_to_llm = False`);
- an explicit opt-out, for a model allowed to read personal data: `egress_guard: false`
  on the executor (`openai`, `pydantic-ai`, `python`), `Orchestrator(egress_exempt=["name"])`,
  or `egress_guard=False` for all.

`verify` also reports every `fallback`/`error` path reaching an LLM.

> **A configuration is code.** `callable`, `output_model`, `output_type` and hooks
> designate Python modules that are **executed** at load time; likewise, a `gliner-onnx`
> export contains a `gliner_onnx.py` that is executed. Only load trusted configurations
> and exports.
>
> The folder of the configuration is searched **only during the import** of these modules
> (`sys.path` is restored afterwards): a file placed next to it does not shadow a module of
> the same name for the rest of the process. So import your local modules at the top of
> the file. Two configurations whose folders each contain a module with the same name
> (`tools.py`) are reported with a `ConfigError` ("name conflict") instead of silently
> sharing the first one loaded.

## `humans`

| `type` | Parameters |
|---|---|
| `approve_all` | `trial_only: true` declares the automatic approval a trial: it only silences the `AutoApprovalWarning` of the Python API (0.7.0); on the command line, `run`/`resume` refuse any `approve_all` without `--allow-approve-all` (0.8.0). Default for the `default` reviewer only |
| `reject_all` | — |
| `reject_if_matches` | `pattern`: regular expression searched in the text and the output |
| `interactive` | — (terminal) |

A named reviewer without a policy is refused: no silent approval.

**`approve_all` is not a review.** The `default` reviewer without configuration approves
everything; `verify` (and `petri-decide verify`) then shows a warning, as for any
reviewer configured as `approve_all`. Since 0.7.0, building an orchestrator with such a
reviewer also emits an `AutoApprovalWarning` (and a log line), unless the configuration
declares it a trial: `{type: approve_all, trial_only: true}`, as the reference workflow
does. The Python API never refuses such a reviewer: `trial_only` only silences the
`AutoApprovalWarning`. An automatic approval never turns a failure into a success when
the net declares `success` (proven by `verify`). In production, choose `interactive`,
`reject_if_matches` or your own policy (`Orchestrator(human=...)`).

**On the command line (`petri-decide run` / `resume`)**, any automatic approval is
refused (exit code 2) without `--allow-approve-all`: a reviewer missing from `humans`, and
since 0.8.0 a reviewer declared `type: approve_all` in the configuration too, even `trial_only`
(as in the starter project; in 0.7.1 it was accepted with a warning and the flag had no
effect). With the flag, a warning is printed on the error output at each run.
The Python API never refuses: `AutoApprovalWarning` unless `trial_only`, and `verify()`
warns.

**Abandonment after failure.** A run can reach a terminal place although the last
execution of an executor failed (for example `give_up` after the retries, then automatic
approval): `result.warnings` reports it ("… the last execution of run_llm failed
(abandonment after failure) …"), as does `extra.last_execution_failed` of the
`run_finished` event. Check `result.warnings` or `result.errors` before using
`result.output`.
