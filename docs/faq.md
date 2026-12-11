# FAQ and troubleshooting

First reflex: `petri-decide doctor workflow.yaml` (no request sent). It reports missing
extras, missing key variables, an invalid or unproven workflow, a GLiNER model not found,
an audit key that is too short.

## Installation and configuration

**`YAML files require PyYAML …`**
PyYAML has been a dependency since 0.4; the environment was installed without the
dependencies (`pip install --no-deps`): `pip install pyyaml`.

**`router gliner: module 'gliner2' not found; install the extra …`**
`pip install "petri-decide[gliner]"` (PyTorch, heavy) or, without PyTorch, an ONNX export
with `pip install "petri-decide[onnx]"` and `router: {type: gliner-onnx, export_dir: …}`.

**`incomplete GLiNER ONNX export in …: model.onnx not found`**
`export_dir` is relative to the configuration file; check it, as well as `model_file`
(for example `model_int8.onnx`).

**`routing.tri.detectors: unknown detector(s) ['pii_gliner']`**
The built-in detectors are `pii` and the `gliner-entities` and `token-pii` types. A custom detector passed
in Python (`Orchestrator(detectors=…)`) does not exist for the CLI: declare it in the
root key `detectors` (`pii_gliner: {class: "my_module:MyDetector", options: {…}}`), see
[Custom detectors](routing.md#custom-detectors).

**`duplicate key 'finish' (line 7, column 5; first occurrence line 6)`**
Two entries have the same name in the same block: rename or delete one of them.

**`… designate the same setting: give only one`**
A setting and its old alias are given together (`instructions` and `system`,
`output_type` and `output_model`, `settings` and `extra_body`): keep the new name.

**`Verification: FAILED` at startup (`VerificationError`)**
The net can deadlock, loop or exceed a budget. `petri-decide verify workflow.yaml` shows
each violation with its **witness path** (the sequence of transitions that leads to it).
See [Verification](verification.md).

**`store_conflict: A and B write the same store key …`**
Two executors run in the same parallel batch would write the same key: use distinct
`store` keys or `net.parallel: false`.

## Executors and LLMs

**`environment variable SCW_SECRET_KEY absent or empty … (no request sent)`**
Set the variable in the environment of the process (`export`, `$env:` in PowerShell,
secret manager). A `.env` file is not read automatically: load it
(`set -a; . ./.env; set +a`). A local server without a key (Ollama) is declared without
`api_key_env`.

**`HTTP 401 … API key refused` / `HTTP 403 … access denied … invalid key … or no rights`**
Wrong key, expired, or from another provider (Scaleway answers 403 to an invalid key).
Also check that `base_url` matches the provider of the key.

**`HTTP 404 … model … or address not found`**
Inexact model name or `base_url` without `/v1`.

**`HTTP 429 …`**: quota or rate exceeded; reduce `--concurrency`, space out the runs, or
increase the quota. **`HTTP 5xx …`**: incident at the provider; the net handles the
failure (`on_failure`, budgeted retry).

**`total deadline exceeded (60 s) waiting for …`**
The model took longer than `timeout` (total deadline of the call). Increase `timeout` in
the executor, or `timeout: null` for no deadline (not recommended in production).

**`request limit reached` / `BudgetExceeded`**
The executor exceeded its `max_calls` (or the run's `net.max_calls` budget). Increase the
bound in the workflow: `verify` then proves the global bound again.

**`TypeError … read-only …`** in an executor
`task.data` and the outputs are read-only: copy before modifying (`dict(task.data)`), or
write a shared result through `store`.

## Execution, resumption, audit

**All my requests go to human review**
The router's confidence stays below `tau`. With GLiNER, the probability of the best label
rarely exceeds 0.6: `petri-decide calibrate workflow.yaml labeled.jsonl
--target-accuracy 0.9` recommends a threshold. See [Calibration](calibration.md).

**`reviewer(s) default without a policy in humans: the reviews would be approved
automatically …`** (exit code 2)
`petri-decide run` refuses to approve silently. Configure `humans.default`
(`interactive`, `reject_if_matches`…), or for a trial `--allow-approve-all`. Since 0.8.0
the same refusal applies to a reviewer declared `approve_all` (`reviewer(s) default
configured as approve_all …`), the starter project included.

**`run 'r1' already running (process 4242 on host …)`**
Another process is running this `run_id`. Wait for it to finish; if it was killed, the
lock was released by the system: start again with `resume`.

**`the configuration changed since this checkpoint (force=True to override)`**
The workflow (or its calibration) was modified since the start of the run. Resume with
the old configuration, or `resume(run_id, force=True)` / `petri-decide resume … --force`
if the change has no effect on this run.

**`… pass it to Orchestrator(checkpoint_models=[...])`** on resumption
The checkpoint contains a Pydantic model that no executor declares (neither
`output_type` nor a return annotation): add the class to `checkpoint_models`.

**`audit key too short (PETRI_AUDIT_KEY)`** or **`audit key too weak`** (0.6.0)
At least 16 random characters, and an estimated entropy of at least 64 bits (a repeated
character or a short pattern is refused):
`python -c "import secrets; print(secrets.token_urlsafe(32))"`.

**`base_url ...: plain http to a remote host`** (0.6.0)
The API key and the prompts would travel in clear. Use `https`; for a trusted local
network, set `allow_insecure_http: true` on the executor.

**`audit-verify`: `NOT AUTHENTICATED (key missing)`**
The file is signed: set `PETRI_AUDIT_KEY` (or `--key-env OTHER_VARIABLE`).

## Windows

**`\u2713` characters in a redirected output**
The redirected console is not in UTF-8: petri-decide escapes the characters it cannot
represent instead of crashing. For readable symbols: `set PYTHONUTF8=1` (or
`$env:PYTHONUTF8 = "1"`).

**`.lock` files in the checkpoint folder**
Present during a run; deleted at the end (including on Windows since 0.4). A `.lock`
left by a killed process does not block the resumption.

**Still stuck?**
Search or open an issue on [github.com/Benyamine511/petri-decide](https://github.com/Benyamine511/petri-decide/issues), with the output
of `petri-decide doctor` (it never shows the value of a key). Security flaws are
reported privately: see [SECURITY](../SECURITY.md).
