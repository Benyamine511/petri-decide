# Command line

| Command | Role |
|---|---|
| `petri-decide init [FOLDER \| FILE.yaml] [--template no-llm\|openai\|strands-decider\|gliner] [--provider scaleway\|openai\|mistral\|ollama] [--force]` | with a folder: creates a starter project (commented workflow, calibration examples, `.env.example` without values, README); with a `.yaml` file (or without argument: `workflow.yaml`): only writes the workflow, as before; `--template sans-llm` is accepted as an alias of `no-llm` |
| `petri-decide doctor [CONFIG] [--json] [--load-models] [--compare-quantized] [--profile P]` | offline diagnosis: Python, extras, key variables declared by the workflow (present or not, never their value), audit key, loading and proof of the workflow, access to the GLiNER, `strands-decider` and `token-pii` models (pins and `sha256` of the `strands-decider` and `token-pii` files); exit code 1 on an error; warns on an INT8 `model_file`; `--compare-quantized`: fp32 vs INT8 on the point examples (see [Routing](routing.md#int8-avoid-with-the-multilingual-export)); checks of the `production-strict` profile when the workflow declares it, or with `--profile production-strict` ([Production](production.md#the-production-strict-profile)) |
| `petri-decide verify CONFIG [--no-smoke] [--json]` | formal proof + control examples |
| `petri-decide try CONFIG TEXT [--point P]` | routing decision, without execution |
| `petri-decide run CONFIG INPUT [--out F] [--concurrency N] [--audit F] [--checkpoints D] [--retention 30d] [--allow-approve-all] [--require-audit-key] [--keep-finished-data]` | runs a text or a `.jsonl` file; `--require-audit-key` refuses to start without `PETRI_AUDIT_KEY` (without it, `--audit` gives a warning on stderr); `--keep-finished-data` keeps the raw request in the checkpoints of finished runs (erased by default since 0.6.0); `--retention` automatically purges the checkpoints of finished runs older than the duration; `--concurrency` must be at least 1 (exit code 2 otherwise, 0.8.0); any automatic approval — a reviewer without a policy in `humans` or one declared `approve_all` in the configuration, even `trial_only` — is refused (exit code 2) unless `--allow-approve-all` (same rule for `resume`; 0.8.0: in 0.7.1 a declared `approve_all` only warned), with a warning on stderr when accepted |
| `petri-decide resume CONFIG RUN_ID --checkpoints D [--audit F] [--force-config] [--accept-unsigned] [--retention 30d] [--allow-approve-all] [--require-audit-key] [--keep-finished-data]` | resumes an interrupted run; `--force-config` accepts a configuration changed since the checkpoint (it does not disable the signature check); `--accept-unsigned` accepts an unsigned 0.5.0 checkpoint, only without audit key (refused with a key, whatever the options); `--force` is a deprecated alias of `--force-config`; without audit key, each resume warns that the checkpoint integrity is not guaranteed; the other options as for `run` |
| `petri-decide calibrate CONFIG LABELED [--point P] [--target-accuracy 0.9 [--observed-accuracy] [--max-out-of-scope 0.05]] [--conformal --alpha A --mode M --out F --eval F] [--fit-temperature] [--json]` | `tau` sweep (with `--target-accuracy`: recommended `tau`, whose 95 % Wilson lower bound must reach the target since 0.6.0; `--observed-accuracy`: 0.5.0 rule; `--max-out-of-scope`: also caps the share of out-of-scope examples, label `fallback`, routed automatically, 0.6.1) or conformal calibration; `--fit-temperature`: value for the point's `temperature` key (lowest negative log-likelihood) |
| `petri-decide evaluate CONFIG EVAL [--point P] [--router TYPE\|JSON ...] [--json]` | 0.7.0: routing report of the full gate on a labeled set (`.jsonl` of `{text, label, tags}`; `label`: a label, a list of acceptable labels or `fallback`): coverage, fallback rate, wrong automatic routes, accuracy of the automatic routes with its 95 % lower bound, precision and recall per label, results per case family, confusion matrix; `--router` (repeatable) replaces the point's router to compare routers on the same set, a router that cannot be loaded is reported unavailable (see [Routing](routing.md#evaluating-the-routing-070)) |
| `petri-decide fit-bias CONFIG TEXTS [--point P] [--out label_bias.json] [--json]` | per-label bias fitted on unlabeled texts (`.jsonl` of `{text}` lines; labels ignored), written for the point's `bias` key; recalibrate afterwards (see [Calibration](calibration.md#optional-per-label-bias-and-temperature-050)) |
| `petri-decide audit-verify FILE [--key-env VAR] [--previous-key-env VAR ...] [--allow-incomplete] [--head FILE] [--json]` | verifies the chain of an audit file (see [Governance](governance.md)); `--previous-key-env` (0.6.0, repeatable): variable holding a former key, for a file spanning a key rotation; `--head` (second round of 0.6.0): head of the audit to compare, by default `FILE.head` next to the file (written by `JsonlAuditSink`): the last runs deleted are reported, runs out of order too |
| `petri-decide purge FOLDER --older-than 30d [--all] [--json]` | deletes the checkpoints of **finished** runs older than the duration (`30d`, `12h`, `45m`, `3600s`, `0`: all); `--all` includes interrupted runs (no resumption possible afterwards); a run in progress is never touched |
| `petri-decide effects list STORE [--all] [--json]`, `effects show STORE KEY`, `effects resolve STORE KEY --as succeeded\|failed\|retry\|compensated --by WHO [--note TEXT] [--value JSON] [--leases DIR]`, `effects summary STORE [--json] [--now T]` | human review of external effects (ADR 0004): `list` the effects waiting for a person (`--all`: every effect); `show` one record and its history; `resolve` records a decision, under the run's lease with `--leases` (required when the effect was written under a run coordinator's lease, not under the 0.8.1 run lock; a missing directory, or one without a lease file of the run, is refused), then `resume` the run; `summary` counts by state with the age of the oldest open effect (`--now`: fixed time, for tests). No content is printed beyond the stored result (see [External effects](effects.md)) |
| `petri-decide migrate-checkpoints CONFIG --checkpoints D [--audit FILE] [--allow-unchecked] [--accept-unsigned] [--require-audit-key] [--json]` | rewrites the checkpoints written by 0.8.1 or earlier in the current format (`checkpoint@3`, with generation and freshness record), after the checks of a resumption (audit key, signature, configuration) and against the JSON Lines audit `--audit FILE` (required; `--allow-unchecked` to migrate without it); a checkpoint the audit shows to be earlier than its run is left unmigrated and reported (exit code 2); nothing is executed, no event is emitted; checkpoints already in the current format are left unchanged; optional: older checkpoints are read as they are (see [Persistence](persistence.md)) |

## Formats

- Input of `run`: a text, or a `.jsonl` file of `{"text": ..., "data": {...}, "id": ...}` lines.
  An input that ends with `.jsonl` must be an existing file (otherwise exit code 2,
  "file not found"). The `id` of a line (text or integer, 1 to 128 characters among
  letters, digits, `_`, `-`, `.`) becomes the `run_id`: `petri-decide resume CONFIG id`
  resumes that line, and running the same file again with `--checkpoints` refuses the runs
  already present instead of replaying them. Two lines with the same `id`: exit code 2.
  Without `id`, a random `run_id` is assigned (column `id` = line number).
- Output of `run`: `.csv` (one line per run) or `.jsonl` (complete result), otherwise the
  standard output.
- Labeled examples: `.jsonl` of `{"text": ..., "label": ...}` lines.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | verification failed, at least one run in error, or altered audit (`audit-verify`) |
| 2 | usage or configuration error |

`run` and `resume` sign the audit with the key of the `PETRI_AUDIT_KEY` variable if it is
set (HMAC-SHA256); otherwise the audit is chained with plain SHA-256.

With `PETRI_DECIDE_STRICT_SUPPLY_CHAIN=1`, the commands that build the routers (`verify`,
`try`, `run`, `resume`, `calibrate`, `fit-bias`) refuse a GLiNER model without a
40-character commit `revision:`, a Hub `token-pii` model without one, or an
ONNX export without `sha256:` for `gliner_onnx.py` (`ConfigError`, exit code 2) instead of warning
([Production](production.md#supply-chain-models-and-exports)). `doctor` does not refuse:
it loads no model and reports the missing pin as a warning line, strict mode or not, so
that it stays usable to find what to pin.

The `run` command only runs with the executors of the configuration; for Python
executors, use `type: python` or the API.

## `doctor`

```console
$ petri-decide doctor workflow.yaml
petri-decide 0.6.0 — diagnosis
✓ python: Python 3.12.14 (≥ 3.11 required)
✓ pyyaml: installed (core dependency: YAML workflows)
· extra gliner: missing, useful for: router type: gliner (pip install "petri-decide[gliner]")
✓ workflow: workflow.yaml loaded
✗ executor llm: variable SCW_SECRET_KEY absent or empty: set it (see .env.example) before run; ...
✓ verification: formal proof succeeded
⚠ audit key: PETRI_AUDIT_KEY not set: the audit is chained (SHA-256) but not signed; ...
summary: 1 error(s), 1 warning(s) — to fix
```

Statuses: `✓` ok, `·` information, `⚠` warning, `✗` error (exit code 1). `doctor` sends
**no** request: it does not check that a key is valid, only that it is present. For a
Hugging Face GLiNER model, it looks at the local cache; `--load-models` actually loads the
models (downloading them if needed) then runs the control examples. `--json` gives
`{"version", "config", "ok", "errors", "warnings", "checks": [{"name", "status",
"message"}]}`. In Python: `petri_decide.doctor.diagnose()`.

## `init`

```console
$ petri-decide init my-project --template openai --provider scaleway
Project openai, scaleway created in my-project:
  workflow.yaml
  requests.jsonl
  labeled.jsonl
  labeled_eval.jsonl
  .env.example
  README.md
  .gitignore
Next steps:
  1. cp .env.example .env, fill in SCW_SECRET_KEY, then load it
  2. petri-decide doctor my-project/workflow.yaml
  3. petri-decide verify my-project/workflow.yaml
  4. petri-decide run my-project/workflow.yaml my-project/requests.jsonl --allow-approve-all
```

| `--template` | Routing | `llm` executor |
|---|---|---|
| `no-llm` (default; alias `sans-llm`) | keywords | `echo` (no dependency, no key) |
| `openai` | keywords | OpenAI-compatible server (`--provider`, default `scaleway`) |
| `strands-decider` | local Strands Decider 2B (extra `[strands-decider]`; fp32 on CPU: 9.64 GB peak, 707 ms p50 per decision, measured), calibrate `tau` | `echo`, or an LLM if `--provider` is given |
| `gliner` (legacy) | local GLiNER2 (extra `[gliner]` or `[onnx]`), starting `tau: 0.4` | `echo`, or an LLM if `--provider` is given |

| `--provider` | `base_url` | `model` | `api_key_env` |
|---|---|---|---|
| `scaleway` | `https://api.scaleway.ai/v1` | `mistral-small-3.2-24b-instruct-2506` | `SCW_SECRET_KEY` |
| `openai` | `https://api.openai.com/v1` | `gpt-4o-mini` | `OPENAI_API_KEY` |
| `mistral` | `https://api.mistral.ai/v1` | `mistral-small-latest` | `MISTRAL_API_KEY` |
| `ollama` | `http://localhost:11434/v1` | `qwen2.5:7b` | — (local server) |

No key is ever written: `.env.example` only contains variable names and `.gitignore`
excludes `.env`. An existing file is not overwritten without `--force`.
In Python: `petri_decide.scaffold.write_project(folder, "openai", "mistral")`.
