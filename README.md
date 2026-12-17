# petri-decide

[Version française](https://github.com/Benyamine511/petri-decide/blob/main/README.fr.md)

**Catch workflow bugs in your LLM agents (infinite retries, dead ends, success after a failure) before the workflow runs, not in production.**

Most agent frameworks run a graph and you find out at run time whether it loops, gets stuck, or marks a failed run as done. petri-decide describes the control flow as a Petri net and explores **every possible run** before execution. If a run can deadlock, never terminate, exceed its budget, or reach a success state after a failure, the workflow refuses to start and shows the path that breaks it.

```bash
pip install petri-decide
```

Remove the "give up" branch of the bundled reference workflow, so a failed LLM retry has nowhere to go:

```python
import yaml
from petri_decide import VerificationError, example_config, load

wf = yaml.safe_load(example_config().read_text())
del wf["net"]["transitions"]["give_up"]
open("workflow.yaml", "w").write(yaml.safe_dump(wf, sort_keys=False))

try:
    load("workflow.yaml")
except VerificationError as err:
    print(err)
# VerificationError: Verification: FAILED (18 states explored)
# ✗ deadlock: run stuck, tokens left: {'retry': 1}
#     witness: route_llm → llm_failed → relaunch → llm_failed

workflow = load(example_config())  # unmodified: proven at load time, no key, no model
result = workflow.run("Compare les offres A et B et recommande la meilleure.")
print(result.final_state, " > ".join(result.path))  # deployed route_llm > run_llm > approve
```

- **Proven before execution**: no deadlock, termination, step and model-call budgets, success only after a successful execution.
- **Local routing**: a local, non-generative classifier with conformal calibration chooses the route; no generative LLM picks the next step.
- **PII and egress guard**: data and executor outputs are checked before they are sent; if something is flagged, nothing is sent.
- **Signed audit**: chained, HMAC-signed trail without request text or model output, verifiable with `petri-decide audit-verify`.
- **Production reliability (0.9.0)**: opt-in `production-strict` profile, crash recovery, single-host lease coordinator, explicit lifecycle for external effects.

**Verifiable agent orchestration.** You cannot prove what a model will say. You can prove what the system will do
**whatever it says**.

It works alongside agent libraries such as Pydantic AI (optional adapter). Limits: the proofs cover the workflow, not answer quality or routing accuracy; the coordinator is single-host; PII detection cannot catch every personal datum. [Verification](https://github.com/Benyamine511/petri-decide/blob/main/docs/verification.md) · [Production](https://github.com/Benyamine511/petri-decide/blob/main/docs/production.md).

## Installation

```bash
pip install petri-decide                 # core (single dependency: PyYAML), Python ≥ 3.11
pip install -e .                         # or from a copy of the sources
```

Extras (the local-model ones are heavy and never in `[all]`, which combines `[pydantic]`,
`[pydantic-ai]` and `[otel]`):

- `[strands-decider]`: the `strands-decider` router (Strands Decider 2B, PyTorch), the
  recommended local router since 0.8.0. **Heavy on CPU**: fp32 weights, measured 9.64 GB
  peak memory and 707 ms (p50) per decision (8 threads, Python 3.13): plan for it or use a GPU,
  and [calibrate `tau`](https://github.com/Benyamine511/petri-decide/blob/main/docs/routing.md#the-strands-decider-router-080).
- `[gliner]` (GLiNER2, PyTorch) and `[onnx]` (GLiNER2 exported to ONNX, without PyTorch): the
  legacy routers, still supported; the fp32 ONNX export is the lighter one (about 399 ms per
  message, ~1.5 GB model file, measured).
- `[token-pii]` (ONNX int8, no PyTorch) and `[token-pii-torch]` (transformers): the
  `token-pii` detector for names and entities.
- `[pydantic-ai]` (`pydantic-ai-slim[openai] >= 2.64`), `[pydantic]`, `[otel]`.

## Hello world (no key, no model)

```python
from petri_decide import example_config, load

workflow = load(example_config())  # bundled reference workflow, proven at load time
result = workflow.run("Compare les offres A et B et recommande la meilleure.")
print(result.final_state, " > ".join(result.path))
```

```text
deployed route_llm > run_llm > approve
```

The reference workflow's example data is French (routing measured on French requests);
the library itself (messages, errors, CLI) is in English.

## Quick start

```bash
petri-decide init my-project                       # commented starter project
petri-decide doctor my-project/workflow.yaml       # diagnosis: extras, keys, proof
petri-decide verify my-project/workflow.yaml       # formal proof + control examples
petri-decide try my-project/workflow.yaml "Compare A et B"
petri-decide run my-project/workflow.yaml my-project/requests.jsonl --out results.jsonl --allow-approve-all
```

With a real OpenAI-compatible LLM (Scaleway, OpenAI, Mistral or Ollama: only
`base_url`, `model` and `api_key_env` change):

```bash
petri-decide init my-project --template openai --provider scaleway
export SCW_SECRET_KEY=...                          # never in a committed file
petri-decide doctor my-project/workflow.yaml
```

In Python, `load` accepts a path, a `dict` or a `WorkflowConfig`, and the same options
as `Orchestrator`:

```python
import petri_decide
from petri_decide import FileCheckpointStore, JsonlAuditSink

workflow = petri_decide.load(
    "my-project/workflow.yaml",
    executors={"agent": lambda task: f"processed: {task.text}"},  # egress-guarded
    audit=JsonlAuditSink("audit.jsonl"),
    checkpoints=FileCheckpointStore("checkpoints/"),
    retention="30d",
)
result = workflow.run("Compare les offres A et B et recommande la meilleure.")
result.final_state, result.path, result.output, result.calls
```

## What is guaranteed

`verify` explores **all** possible runs (each label, fallback and router error, each
outcome of executors and reviews) and proves: no deadlock, termination, budgets, bounds
on steps and **counted model calls**, success states (`net.success`) reached only after a
successful execution. The orchestrator refuses to start otherwise.

These proofs are about the net. A run can still **stop with an exception**: malformed
input without an `error` transition (`MalformedInput`) or an executor failure without
`on_failure` (`RunError`), two cases that `verify` reports; failing audit or checkpoints
(*fail-closed*: no processing without a trace); a run already in progress
(`RunLockedError`). A model call made by custom code without `task.charge()` /
`task.record()` is not counted.

At run time: local routing without an LLM; routes forbidden when a detector fires
(`pii`: e-mails, phones, IBANs, NIR, cards, addresses, birth dates, by regular
expressions and checksums, **not names**: add [`token-pii`](https://github.com/Benyamine511/petri-decide/blob/main/docs/routing.md#the-built-in-token-pii-detector-070)); an **egress guard** on
every executor, functions included, checks the text, data and outputs about to be sent
(a flag sends nothing; local code declares `sends_to_llm = False`); resumption after a
crash (*at least once*); one active run per `run_id`; an audit without text or model
output, chained and verifiable (`petri-decide audit-verify`, HMAC, `PETRI_AUDIT_KEY`).

**Not guaranteed:** the quality of the answers and the accuracy of the routing, which are
*measured* (`calibrate`, conformal prediction). Details and limits:
[Verification](https://github.com/Benyamine511/petri-decide/blob/main/docs/verification.md), [Production](https://github.com/Benyamine511/petri-decide/blob/main/docs/production.md).

## Documentation

| Guide | Contents |
|---|---|
| [Getting started](https://github.com/Benyamine511/petri-decide/blob/main/docs/getting-started.md) | from hello world to a project with an LLM, step by step |
| [Production](https://github.com/Benyamine511/petri-decide/blob/main/docs/production.md) | keys, signed audit, locks, retention, calibration, monitoring, limits |
| [Migration 0.9](https://github.com/Benyamine511/petri-decide/blob/main/docs/migration-0.9.0.md) · [Migration 0.8](https://github.com/Benyamine511/petri-decide/blob/main/docs/migration-0.8.0.md) · [Migration 0.7](https://github.com/Benyamine511/petri-decide/blob/main/docs/migration-0.7.0.md) · [Migration 0.6](https://github.com/Benyamine511/petri-decide/blob/main/docs/migration-0.6.0.md) · [Migration 0.5](https://github.com/Benyamine511/petri-decide/blob/main/docs/migration-0.5.md) · [Migration 0.4](https://github.com/Benyamine511/petri-decide/blob/main/docs/migration-0.4.md) | behavior changes and how to adapt |
| [FAQ and troubleshooting](https://github.com/Benyamine511/petri-decide/blob/main/docs/faq.md) | common error messages and fixes |
| [Concepts](https://github.com/Benyamine511/petri-decide/blob/main/docs/concepts.md) | architecture, transition roles, the one-step rule |
| [Configuration](https://github.com/Benyamine511/petri-decide/blob/main/docs/configuration.md) | complete key reference |
| [Routing](https://github.com/Benyamine511/petri-decide/blob/main/docs/routing.md) · [Calibration](https://github.com/Benyamine511/petri-decide/blob/main/docs/calibration.md) | decision gate, constraints, `tau`, GLiNER, conformal |
| [Executors](https://github.com/Benyamine511/petri-decide/blob/main/docs/executors.md) · [Idempotency](https://github.com/Benyamine511/petri-decide/blob/main/docs/idempotency.md) | functions, OpenAI-compatible LLMs, Pydantic AI, HTTP errors; payments and e-mails executed once |
| [Verification](https://github.com/Benyamine511/petri-decide/blob/main/docs/verification.md) | what is proven, and what is not |
| [Governance](https://github.com/Benyamine511/petri-decide/blob/main/docs/governance.md) | audit, provenance, human reviews |
| [Persistence](https://github.com/Benyamine511/petri-decide/blob/main/docs/persistence.md) | checkpoints, resumption, retention, Windows |
| [Conformance kit](https://github.com/Benyamine511/petri-decide/blob/main/docs/conformance.md) | check your own store, audit sink, router, executor or review policy against its contract |
| [Command line](https://github.com/Benyamine511/petri-decide/blob/main/docs/cli.md) | every command and option |
| [API reference](https://github.com/Benyamine511/petri-decide/blob/main/docs/api.md) | every public object: signature and role (generated from the code) |

Examples: [`examples/`](https://github.com/Benyamine511/petri-decide/tree/main/examples) (hello world, real LLM, quick
start, insurance claims with a parallel fan-out).
History: [CHANGELOG](https://github.com/Benyamine511/petri-decide/blob/main/CHANGELOG.md).

## Contributing

Bugs and questions: [issues](https://github.com/Benyamine511/petri-decide/issues).
Development setup, checks and conventions: [CONTRIBUTING](https://github.com/Benyamine511/petri-decide/blob/main/CONTRIBUTING.md).
Security flaws (privately): [SECURITY](https://github.com/Benyamine511/petri-decide/blob/main/SECURITY.md).
Code of conduct: [CODE_OF_CONDUCT](https://github.com/Benyamine511/petri-decide/blob/main/CODE_OF_CONDUCT.md).

## License

Apache-2.0. Strands Decider 2B (Strands Agents) and GLiNER2.5-Decide (Fastino) are models
distributed under Apache-2.0.
