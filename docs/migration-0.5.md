# Migrating to 0.5 (from 0.4.2 to 0.5.0, released 2026-10-08)

0.5.0 adds options (all off by default) and a few safety or reliability fixes. The public
Python API is kept: no name was removed, only arguments, keys and aliases were added.
Machine-readable identifiers are **unchanged**: decision reasons (`all_forbidden`,
`below_tau`...), audit event names (`run_started`, `decision`...), audit fields and YAML
keys, so dashboards and existing audit files keep working.

## Breaking changes

Each change below is justified by safety or reliability; each row gives the exact line
that restores the 0.4 behavior when one exists.

| Change | Who is affected | Restore the 0.4 behavior |
|---|---|---|
| GLiNER points (`router.type` `gliner` or `gliner-onnx`): a reserved GLiNER2 marker (`(`, `)`, `[P]`, `[L]`, `[C]`, `[E]`, `[R]`, `[DESCRIPTION]`, `[EXAMPLE]`, `[OUTPUT]`) in `instruction` or in a label `description`, or in an example text sent with `few_shot: true`, is refused with a `ConfigError` at load time | configurations whose GLiNER instruction or descriptions contain such characters. With `gliner` (PyTorch) every request already failed (`SchemaError` from gliner2, decision `router_error`, sent to the fallback); with `gliner-onnx` the characters went verbatim into the prompt | no switch: gliner2 itself refuses these strings because they corrupt the alignment between scores and labels. Rephrase, for example `instruction: "Which service is concerned, if any?"` instead of `"Which service (if any)?"` |
| `gliner` and `gliner-onnx` points without `max_chars` accept at most **2000** characters (20000 before); a longer text is a malformed input (transition `error`, or `MalformedInput` without one). `verify` and `doctor` warn when a GLiNER point accepts more than 2000 | GLiNER points that route long texts without setting `max_chars`. The model reads the whole text: 13.6 s measured for one message of ~2,500 tokens, and off-topic padding changed decisions | on the point: `max_chars: 20000` |

## English messages and outputs

From 0.5.0 the library is in English: error messages, warnings, verification reports,
`doctor` output, CLI help and output, the files written by `petri-decide init`, and the
two short instructions that the LLM executors add to the prompt. This is not a
configuration change and there is no switch to get the French texts back. What is
**not** affected: decision reasons, audit event names and fields, YAML keys, exception
classes, exit codes, the JSON structure of `--json` outputs, and the audit verification
values `"terminé"` / `"incomplet"` (`report.runs`) and `"mixte"` / `"inconnu"`
(`report.file_mode`), which are machine-readable and kept as they were in 0.4.

| Change | Who is affected | What to do |
|---|---|---|
| Every human-readable message (exceptions, warnings, `verify`/`doctor`/`audit-verify` summaries, CLI output) is in English | scripts or alerts that match French message text | match on machine-readable data instead: exception types, `--json` outputs, decision `reason` codes, audit event names, exit codes |
| `doctor` check names are in English (`"name"` field of `doctor --json`): `clé d'audit` → `audit key`, `vérification` → `verification`, `orchestrateur` → `orchestrator`, `exemples de contrôle` → `control examples`, `routeur <point>` → `router <point>`, `détecteur <name>` → `detector <name>`, `exécutant <name>` → `executor <name>`; `python`, `pyyaml`, `extra <name>` and `workflow` are unchanged | scripts that read `doctor --json` by check name | update the names you filter on |
| `OpenAICompatible` with `output_type` adds "Answer only with a valid JSON object that follows this schema:" (was French); on a retry, both LLM executors add "Previous failed attempts:" (was French) | prompts that relied on the French wording of these two technical instructions | none needed in general; your own `instructions` are sent unchanged. Re-run your evaluation set if you measured answer quality with 0.4 |
| `petri-decide init --template sans-llm` is now `--template no-llm`; the old name stays accepted as an alias | nobody (the alias keeps scripts working) | optionally write `--template no-llm` |
| Files written by `petri-decide init` (comments, README, LLM instruction) are in English; the reference workflow's routing data (labels, descriptions, keywords, examples) stays French because its measurements were made on French requests | new projects only; existing files are never rewritten | none |

The French summaries of previous failures written by 0.4 (for example in a checkpoint
resumed with 0.5) are still recognized when the LLM executors summarize `task.errors`.

## New options (nothing to do)

See the [CHANGELOG](../CHANGELOG.md) for the full list; every option keeps the 0.4
behavior unless you set it.
