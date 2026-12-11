# Migrating to 0.8.0 (from 0.7.1)

0.8.0 adds the `strands-decider` local router (recommended; `gliner` and `gliner-onnx` become
legacy but keep working), the built-in `token-pii` detector (developed as 0.7.0.dev0 and
merged in), and a hard pre-send cap on the wire requests of `PydanticAIExecutor`. It also
closes the findings of the full-framework audit of the published 0.7.1. Nothing is needed for
a workflow you keep as it is, apart from the first row below if you start trials with
`petri-decide run`.

**Upgrade checklist**

1. Command line: `run` and `resume` now refuse (exit code 2) a reviewer declared
   `type: approve_all`, even `trial_only`, unless you pass `--allow-approve-all`. In 0.7.1
   such a run approved every review with a warning and exit code 0.
2. If you use `PydanticAIExecutor`: upgrade to `pydantic-ai-slim >= 2.64`
   (`pip install -U "petri-decide[pydantic-ai]"`) and replace a `FallbackModel` given as
   `model` by the `ModelFallback` capability.
3. If an executor of yours is `async def`, make it synchronous (or wrap it): it is now
   refused at construction.
4. Run `petri-decide verify` and `petri-decide doctor` on your configuration again.
5. Optional: try the `strands-decider` router (see the cost note below) and the `token-pii`
   detector; both are opt-in extras.

| Change | Effect | To adapt |
|---|---|---|
| **`--allow-approve-all` covers every automatic approval** (B6) | `petri-decide run` / `resume` refuse a reviewer declared `approve_all` (even `trial_only`: the starter project, the reference workflow) without the flag. The Python API is unchanged: it never refuses, and `trial_only: true` only silences its `AutoApprovalWarning` | add `--allow-approve-all` to trial runs; use a real policy in `humans` in production. The commands printed by `init` already carry the flag |
| **`max_calls` also caps wire requests** (`PydanticAIExecutor`) | the requests really sent are counted *before* sending, continuation segments (Anthropic `pause_turn`, OpenAI background polling) included; the cap raises `BudgetExceeded`. With a model object, requests are counted at the wrapper, not by `RunUsage.requests`: a continued step used to count as 1 | re-read your `max_calls`: it may now be reached earlier. See [Executors](executors.md) |
| **`pydantic-ai` extra requires `pydantic-ai-slim >= 2.64`** | `get_wrapper_model` appeared in 2.62 and the `ModelFallback` capability in 2.64. An older release raises `ConfigError` at construction (from 0.8.1 the runtime check also refuses 2.62 and 2.63, which have the first but not the second) | upgrade `pydantic-ai-slim` |
| **A `FallbackModel` given as `model` is refused** | its internal attempts would escape the cap (`ConfigError`) | use `PydanticAIExecutor(model, capabilities=[ModelFallback(...)])`; each attempt is counted |
| New `PydanticAIExecutor(capabilities=[...])` | other Pydantic AI capabilities are accepted | — |
| **Async executors refused** (B1) | an `async def` executor (function or `__call__`) is a `ConfigError` at construction; an awaitable returned by a synchronous executor (also nested in a dict, list, tuple or set) takes `on_failure` and is closed. In 0.7.1 the run ended `done` with the coroutine as output | make the executor synchronous |
| **Non-finite floats in an output** (B2) | `NaN` or an infinity, even nested, takes `on_failure` (`ExecutionError`) instead of a raw `ValueError` escaping `run()` | return finite numbers (or `None`) |
| **`evaluate --router` on a single-mapping `routing:`** (B3) | the form `init` writes no longer crashes; an unknown `--point` is exit code 2 | — |
| **`run --concurrency 0` or negative** (B5) | refused (exit code 2) | pass 1 or more |
| **Hex-encoded personal data** (B4) | the `pii` detector, hence the egress guard, decodes hexadecimal runs and spaced/separated bytes, UTF-16, hex of hex and base64 of hex; a hex-encoded address is no longer missed. 0 flagged out of 20,000 SHA-256, SHA-1, MD5 and UUID4 values each (measured, seeded) | none; more outputs can be blocked by the egress guard if they hid personal data |
| New router `strands-decider`, `init --template strands-decider`, extra `[strands-decider]` | local, non-generative router (Strands Decider 2B, Apache-2.0) pinned by commit and sha256; pickle files refused; `doctor` checks the pin. **Plan for the cost**: on CPU the weights are upcast to fp32, peak memory 9.64 GB, latency p50 707 ms per text (measured on this repository, 8 threads, Python 3.13). A GPU or a lighter GLiNER2 ONNX router is the alternative | see [Routing](routing.md#the-strands-decider-router-080) and calibrate `tau` on your own labeled set |
| `gliner` and `gliner-onnx` are legacy | still supported, no runtime warning | none; `strands-decider` is the recommended local router |
| New detector `token-pii`, extras `[token-pii]` (ONNX, no PyTorch) and `[token-pii-torch]` (transformers) | model pinned by commit and sha256 files checked before loading; built-in model detectors (`gliner-entities`, `token-pii`) protect the egress whatever their name (before: only when named `pii` or used by a constraint) | add it to `routing.detectors` and `output_guard.detectors` if names matter to you; see [Routing](routing.md#the-built-in-token-pii-detector-070) |
| Strict supply chain mode (`PETRI_DECIDE_STRICT_SUPPLY_CHAIN=1`) | requires the sha256 of the `strands-decider` weights and base model, not only the commit; `token-pii` without `revision` is a `ConfigError` | pin `revision` and `sha256` (`doctor` tells which) |
| `strands-decider` local `model` | a relative path in a configuration is resolved from the configuration folder, never the current directory; a path written `./`, `../`, `~` or absolute that is not a directory is a `ConfigError` (no silent download of a same-named Hub repository). In Python, write relative paths `./…` | write local checkpoints as `models/sd` or `./models/sd` |
| `strands-decider` probabilities | a value that is not a real number in [0, 1] (`"0.9"`, boolean, `None`, `NaN`, infinity, negative) is a `ContractViolation`: the gate falls back | — |
| `clear_shared_models()` | also drops the Strands Decider engines (about 10 GB on CPU) | call it to free memory |

## Installing the optional models

```bash
pip install "petri-decide[strands-decider]"    # strands-decider router (PyTorch; on CPU,
                                               # install the CPU build of torch first)
pip install "petri-decide[token-pii]"          # token-pii detector, ONNX, no PyTorch
pip install "petri-decide[token-pii-torch]"    # token-pii detector, transformers backend
pip install "petri-decide[pydantic-ai]"        # pydantic-ai-slim[openai] >= 2.64
```

The reference numbers for the three local models are in [Routing](routing.md); the
complete list of changes is in the [CHANGELOG](../CHANGELOG.md).
