# Migrating to 0.5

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

## New options (nothing to do)

See the [CHANGELOG](../CHANGELOG.md) for the full list; every option keeps the 0.4
behavior unless you set it.
