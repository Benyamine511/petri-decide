# Executors

## Contract

An executor is a callable `(TaskView) -> output`:

| The executor… | The net fires… |
|---|---|
| returns a value | the transition itself (success) |
| returns `Outcome("name", value)` | the outcome declared in `outcomes` |
| raises `ExecutionError` (or any exception) | `on_failure`; without `on_failure`: `RunError` |

`TaskView` is **read-only**: `text`, `data`, `output` (last output), `outputs` (per
transition), `errors` (previous failures), `run_id`, `transition`, `max_calls`. Several
executors can run in parallel: none can modify the shared state. To write into
`task.data`, declare `store: key` on the transition.

Read-only is deep: nested dictionaries and lists are `FrozenDict` / `FrozenList` (plain
`dict` / `list` for reading: `json.dumps`, `isinstance`, iteration work), any
modification raises `TypeError`, and other objects (Pydantic models…) are copies private
to the execution. To work on a modifiable copy: `copy.deepcopy(task.data["x"])`,
`dict(...)` or `list(...)`.

**Retries and previous failures.** On a new attempt, `OpenAICompatible` and
`PydanticAIExecutor` add to the prompt a **summary** of the previous failures
(`task.errors`) to help the model correct itself: the last 3 only, a server error reduced
to "server error (HTTP 403)" (never the response body or the URL), control characters
removed, at most 200 characters per line
(`petri_decide.execution.feedback.summarize_errors`, reusable in your executors).

## `max_calls`: the bound that covers internal loops

Each execution has a budget of model calls (`max_calls`, default 1). `verify` derives
from it a proven bound on the whole run, compared to `net.max_calls`.

`net.max_calls` is **also enforced at run time** (useful if the proof is not required,
`require_verified=False`, or after a forced resumption): each execution receives at most
what remains of the run's budget (`task.max_calls` can therefore be lower than the
`max_calls` of the transition; in a parallel batch, the remainder is shared in batch
order). Budget exhausted: the executor **is not called**, the execution fails with
`BudgetExceeded` and the net takes `on_failure`. If an executor declares afterwards more
calls than its budget (`task.record`), the run stops (`RunError`).

Only **counted** calls enter these bounds: those of the bundled executors, and those that
a custom executor declares with `task.charge()` / `task.record()`. A model call made by
custom code without declaring it escapes the bound.

- `OpenAICompatible`: exactly one call per execution;
- `PydanticAIExecutor`: `UsageLimits(request_limit=max_calls)`; an agent with tools cannot
  exceed the bound. For an OpenAI or compatible model given by its name (`base_url`,
  `openai:` prefix), each HTTP request sent is counted, **even when it fails**, and the
  OpenAI SDK no longer has hidden retries (`max_retries=0`). With a model object or
  another provider, the requests that reach the model wrapper are counted (below). Since
  0.8.1 `max_retries: 0` is sent with every request, which also disables the SDK retries
  of the providers that honor the setting (OpenAI, Anthropic, Groq, Google, Mistral,
  Cohere...); `settings={"max_retries": N}` with `N > 0` raises `ConfigError`. `max_calls`
  is also a **hard cap on the wire requests** (since 0.8.0, `pydantic-ai >= 2.64`): see
  [Wire-request cap](#pydantic-ai-wire-request-cap);
- custom executor: call `task.charge()` before each model call, the bound is then
  enforced (`BudgetExceeded` beyond it); if you can only count afterwards,
  `task.record(n)` records `n` calls already made (even beyond the limit) then raises
  `BudgetExceeded` if it is exceeded. Set `max_calls: 0` for pure code.

### Pydantic AI wire-request cap

Pydantic AI's `request_limit` bounds the **steps** of the agent, not the network requests:
the continuation segments of one step (Anthropic `pause_turn`, OpenAI background polling:
up to 10 generation continuations or 1 000 polls) are deliberately not counted there. Since
0.8.0, `PydanticAIExecutor` adds a capability whose `get_wrapper_model` returns a
`WrapperModel` that **counts, then raises `BudgetExceeded` before sending**, at each
`request` / `request_stream`. Pydantic AI calls them once per segment, after
`prepare_model_request`, and cancels the server-side job when the exception is raised.
The count is exact: 1 per request on the wire (a vetoed request is not counted).

**What is capped, exactly.** The cap counts the calls to the model's `request` /
`request_stream`, i.e. what Pydantic AI hands to the provider adapter. Anything that
retries **below** that level (the provider SDK, an HTTP transport with retries, a
`WrapperModel` of your own placed after the cap) sends requests the cap does not see. The
SDK retries are therefore disabled: the executor sends `max_retries: 0` with every request
(0.8.1), and refuses an explicit `settings={"max_retries": N}` with `N > 0` at construction
(`ConfigError`; in 0.8.0, `max_retries: 3` with `max_calls: 1` sent 4 requests). Retry
through the net instead (`on_failure`, a budgeted retry transition), where `verify` proves
the bound. A provider that ignores the `max_retries` setting (Pydantic AI then warns with
`UnsupportedSettingWarning`) keeps its own retries: build its client without retries.

Two caveats:

- **`ModelFallback`, not `FallbackModel`.** The wrapper sees a `FallbackModel` as a single
  model: its internal attempts would be invisible, so `PydanticAIExecutor(FallbackModel(...))`
  raises `ConfigError`. Use the capability instead, each attempt is then counted:

  ```python
  from pydantic_ai.capabilities import ModelFallback

  PydanticAIExecutor("openai:gpt-4o", capabilities=[ModelFallback("anthropic:claude-sonnet-4-5")])
  ```

- **Google long decode.** The *long decode* of Google models continues **inside the
  `google-genai` SDK**: those requests do not go through the model's `request` and escape
  the cap. Only `request` and `request_stream` are counted (no history compaction or
  provider token counting is enabled by the executor).

Requires `pydantic-ai >= 2.64` (`get_wrapper_model` appeared in 2.62, `ModelFallback` in 2.64); an older one
raises `ConfigError` at construction instead of silently running without the cap.

## Output guard

The egress guard checks what an executor is about to **send** to a model; the output
guard (0.7.0) checks what it **returns**, before the output becomes `task.output`,
`task.outputs`, a `store` key read by the next steps, the result of the run and the
checkpoint:

```yaml
output_guard: {policy: block, detectors: [pii, secret]}
```

- **Every executor is inspected, local or remote.** A database lookup or a CRM call can
  return personal data as easily as a model; `sends_to_llm = False` exempts an executor
  from the egress guard, never from the output guard. To keep an output on purpose, set
  `output_policy: allow` on its transition.
- **What is read**: the output in full, recursively, as the egress guard reads data
  (texts, mappings, lists, sets, dataclasses, Pydantic models, NumPy arrays, attributes
  of any object, numbers that are phone numbers without their 0). What cannot be read in
  full (an iterator, an object without readable state, nesting deeper than 32 levels) is
  flagged `uninspectable` and blocked, even under `redact`.
- **Policies**: `block` turns the execution into a failure (`on_failure`, the message
  names the flags only, the output is kept nowhere); `redact` replaces each flagged
  value, a mapping key included, by `[redacted]` and keeps the structure (objects become
  mappings), and blocks when the redacted output is still flagged; `review` fires the
  business outcome `review_outcome` (default `review`), which each guarded execution must
  declare in its `outcomes`, so that `verify` proves the branch, and keeps the output for
  the reviewer; `allow` inspects nothing.
- **Business outcomes** (`Outcome(...)`) are inspected like successes.
- **Validation**: `output_schema: module:Name` on a transition validates the output with a
  Pydantic model (`model_validate`) or a callable (returns `False` or raises to refuse);
  a refusal is a failure naming the invalid fields, never their values.
- **Errors**: with a guard active, an executor's error message that holds personal data or
  a secret is replaced by `[message withheld by the output guard: ...]` in `task.errors`,
  the result and the checkpoint (the audit holds only its fingerprint, the logs only its
  type).
- **The `secret` detector** recognizes credentials in a documented format: PEM private
  keys, AWS and Google keys, GitHub, GitLab, Slack and Stripe tokens, `sk-` API keys,
  JSON Web Tokens, and `password=` / `api_key:` / `token=` followed by a long mixed value.
  Other secrets need your own detector.
- **Counters**: `orch.stats["output_redacted"]`, `["output_review"]`; blocked outputs are
  counted in `execution_failures`.

Limits: detection is the one of the detectors (formats, not meaning: a name alone is
not seen by `pii`, add `gliner-entities`); the request text stays in the checkpoint as
before (protect the folder).

## External effects: idempotency key and receipts

Every executor receives `task.idempotency_key` (`run_id:transition:n`), stable across
retries and resumptions (0.7.0). For a payment, an e-mail or any effect outside the
process, wrap the executor in `Idempotent(executor, FileReceiptStore("receipts/"))`: a
completed call is never repeated, an interrupted one is reported (`OutcomeUnknown`)
instead of being repeated. Details, the remaining window and the transactional outbox:
[Idempotent external effects](idempotency.md).

## No hidden retry

Retries go through the net (see the budgets in [Concepts](concepts.md)). Previous
failures are passed on: `task.errors`, and the bundled executors add them to the prompt
so that the model corrects itself.

## Settings common to both LLM executors

`OpenAICompatible` and `PydanticAIExecutor` accept the **same names** (in Python as in
the YAML):

| Setting | Role | Default |
|---|---|---|
| `model`, `base_url` | model and OpenAI-compatible server | — |
| `api_key_env` / `api_key` | variable read again at each call / fixed key | no key |
| `instructions` | system prompt | none |
| `output_type` | Pydantic class of the output (validated) | text |
| `temperature`, `max_tokens` | generation | 0.0 / nothing (OpenAI); nothing (Pydantic AI) |
| `timeout` | **total deadline** of the call, in seconds; `None` = none | **60 s** |
| `settings` | other fields (`top_p`, `seed`…) | none |

Old names still accepted (aliases): `system` (= `instructions`), `output_model`
(= `output_type`) and, for `OpenAICompatible`, `extra_body` (= `settings`). Giving a name
and its alias at the same time raises `ValueError` (`ConfigError` from the YAML).

The `timeout` covers the whole call: connection, sending, waiting and reading the
response (and, for a Pydantic AI agent, all its requests and tools). When exceeded, it
raises `ExecutionError` ("total deadline exceeded (60 s)…") and the net takes
`on_failure`.

### HTTP errors explained

Both executors translate the common error responses (`ExecutionError` message starting
with `HTTP <code>`, without key or response body):

| Code | Message (excerpt) | To check |
|---|---|---|
| 401 | API key refused; check the variable … | the key, the provider |
| 403 | access denied; … invalid key (some providers, including Scaleway, answer 403 rather than 401) or no rights on the model … | key, project rights |
| 404 | model … or address not found | `model`, `base_url` (often `/v1`) |
| 400, 422 | request refused; model … unknown to this server or setting not supported | `model`, `temperature`, `max_tokens`, `settings` |
| 429 | quota or rate limit reached | wait, `--concurrency`, quota |
| 5xx | provider server error | retry later |

> **No global deadline imposed by the orchestrator.** An executor runs in a thread, which
> cannot be interrupted from the outside without risking an inconsistent state: each
> executor bounds its own duration (`timeout`; for your Python functions, use the
> timeouts of your HTTP/SQL clients).

## OpenAI-compatible LLM (local or remote)

<!-- doc-test: fragment (context variables: Analysis, Pydantic model of the answer) -->
```python
from petri_decide import OpenAICompatible

OpenAICompatible(
    "qwen2.5:7b",
    base_url="http://localhost:11434/v1",  # Ollama, vLLM, TGI...
    output_type=Analysis,
    json_mode=True,
    api_key_env="MY_API_KEY",
)
```

No dependency (`urllib`). With `output_type` (a Pydantic `BaseModel`), the response is
validated; a non-conforming output raises `ExecutionError` with the faulty fields. The
response is bounded by `max_response_bytes` (default 10 MiB, `ExecutionError` "response
too large" beyond it).

Key: `api_key_env="MY_VARIABLE"` is read again at each call. If the variable is missing
or empty, the call fails with `ExecutionError` ("environment variable MY_VARIABLE absent
or empty: set it…", never a value) **without sending or counting anything**, as with
`PydanticAIExecutor`; in a run, the net takes `on_failure`. Without `api_key_env` (local
server), no key is required.

`temperature=None` sends no temperature (models that refuse it); `max_tokens` is only
sent if it is set; `settings` adds fields as is to the request but cannot redefine
`model`, `messages`, `temperature`, `max_tokens`, `response_format` or `stream`.

## Pydantic AI

<!-- doc-test: fragment (context variables: Analysis, my_tool) -->
```python
from petri_decide import PydanticAIExecutor

PydanticAIExecutor(
    "qwen2.5:7b",
    base_url="http://localhost:11434/v1",
    output_type=Analysis,
    instructions="...",
    tools=[my_tool],
)
```

`retries=0` is imposed on the agent: all retries go through the net. A Pydantic AI model
object can also be passed directly. `settings` receives any Pydantic AI `ModelSettings`
setting (`top_p`, `seed`, `extra_body`, or `timeout` **per** HTTP request, on top of the
total deadline); a setting given both as a parameter and in `settings` raises
`ValueError`. An unreachable server raises `ExecutionError` ("unreachable server
(URL)"). Pydantic AI sends `max_tokens` under the name `max_completion_tokens`.

API key of a model given by its name:

- `api_key_env="MY_VARIABLE"`: the variable is **read again at each call** (rotation
  without restart), with `base_url` (OpenAI-compatible server) or without
  (`"openai:gpt-4o"`, or a name without prefix: OpenAI API). If it is missing or empty at
  the time of a call, the call fails with `ExecutionError` ("environment variable
  MY_VARIABLE absent or empty: set it…", never the value) **without sending anything**;
  in a run, the net takes the `on_failure` transition.
- `api_key=`: fixed key (`str` or `Secret`).
- neither: with `base_url`, local server without authentication; without `base_url`, the
  provider's standard variable (`OPENAI_API_KEY`…), read by Pydantic AI.
- `api_key` / `api_key_env` with another provider (`"anthropic:..."`) or with a model
  object: `ConfigError` at startup (in 0.3.0, the option was silently ignored).

## Python function

```yaml
executors:
  scoring: {type: python, callable: "my_rules:score"}   # my_rules.py next to the YAML
```

## Secrets

- a key never appears in `repr`, errors or the audit;
- `api_key_env` is read again at each call (rotation without restart);
- the model never sees the key.

In a regulated sector, give the process **no** key at all: point `base_url` to a
*credential broker* (a proxy that injects the key on the way out, for example Infisical
Agent Vault or an agent gateway) and leave `api_key_env` empty. This is the "proxy" model
of the IETF CB4A draft.
