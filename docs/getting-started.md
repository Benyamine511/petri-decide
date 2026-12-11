# Getting started

This guide goes from hello world to a project that calls a real LLM, in about fifteen
minutes. Every output shown is real.

The reference workflow routes French requests (its labels, keywords and examples are
French data); the library itself, its messages and its CLI are in English.

## 1. Install

```bash
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install petri-decide
petri-decide doctor                              # Python, extras, audit key
```

## 2. Hello world

```python
from petri_decide import example_config, load

workflow = load(example_config())  # bundled reference workflow, proven at load time
result = workflow.run("Compare les offres A et B et recommande la meilleure.")
print(result.final_state, " > ".join(result.path))
```

```text
deployed route_llm > run_llm > approve
```

`load` read the workflow, **proved** that no run can deadlock or loop, then the run
followed the path: routing to `route_llm` (the request looks like a comparison),
execution by `llm` (here a simple `echo`), human review (`approve_all` in the reference
workflow: for trials only).

## 3. Create your project

```console
$ petri-decide init my-project
Project no-llm created in my-project:
  workflow.yaml
  requests.jsonl
  labeled.jsonl
  labeled_eval.jsonl
  .env.example
  README.md
  .gitignore
Next steps:
  1. petri-decide doctor my-project/workflow.yaml
  2. petri-decide verify my-project/workflow.yaml
  3. petri-decide run my-project/workflow.yaml my-project/requests.jsonl --allow-approve-all
```

`workflow.yaml` is commented line by line: the **net** (places, transitions, budgets),
the **routing** (labels, threshold `tau`, detectors and constraints), the **executors**
and the **reviewers**. Verify it:

```console
$ petri-decide verify my-project/workflow.yaml
Verification: OK (19 states explored)
Proven: no deadlock, termination of every run, budgets conserved, at most 5 firing(s) and 2 executor call(s).
Proven: success state(s) reached only after a successful execution, never after a failure: deployed.
Reachable final states: deployed, rejected, failed, pending_review
⚠ reviewer 'default': automatically approves every review (approve_all); ...
Control examples: 3/3 OK
```

Try the routing alone (no execution), then a batch of requests:

```console
$ petri-decide try my-project/workflow.yaml "Compare les offres A et B"
point       : tri
label       : complexe
transition  : route_llm
score       : 0.909  (confident)
$ petri-decide run my-project/workflow.yaml my-project/requests.jsonl --out res.jsonl --allow-approve-all
3/3 runs finished → res.jsonl
```

## 4. Plug in your code

An executor is a plain function that receives an immutable view of the task:

```python
import petri_decide
from petri_decide import ExecutionError, TaskView


def analyze(task: TaskView) -> str:
    task.charge(1)  # declares a model call: the max_calls bound is enforced
    if "urgent" in task.text:
        raise ExecutionError("out of scope")  # → on_failure transition if declared
    return f"analysis of: {task.text}"


workflow = petri_decide.load("my-project/workflow.yaml", executors={"llm": analyze})
print(workflow.run("Compare les offres A et B").output)
```

Like every executor, `analyze` is protected by the **egress guard**: if the text (or the
task `data`) carries personal data that a detector flags, it is not called and the
execution fails with `EgressBlocked`. A function that never sends its input to a model
can say so with `analyze.sends_to_llm = False`; an executor allowed to read personal data
is exempted explicitly (`egress_exempt=["llm"]`, or `egress_guard: false` in YAML).
`workflow.verify()` lists every executor left unguarded
([Configuration](configuration.md#executors)).

## 5. Call a real LLM

```bash
petri-decide init llm-project --template openai --provider scaleway
cd llm-project
cp .env.example .env            # fill in SCW_SECRET_KEY (never committed: .gitignore)
set -a; . ./.env; set +a        # PowerShell: see the instructions in .env.example
petri-decide doctor workflow.yaml
petri-decide run workflow.yaml "Compare les offres A et B et recommande la meilleure." --allow-approve-all
```

The workflow only contains the **name** of the variable (`api_key_env: SCW_SECRET_KEY`).
Other providers: `--provider openai`, `mistral` or `ollama` (local, no key).
Complete example: [`examples/llm`](../examples/llm/).

## 6. Route with a local model: Strands Decider or GLiNER2

Two local, non-generative routers, each with its own extra (the core stays light):

| Router | Extra | Template | Cost, measured on CPU |
|---|---|---|---|
| `strands-decider` (recommended since 0.8.0) | `[strands-decider]` | `--template strands-decider` | fp32 weights: **9.64 GB peak memory, 707 ms p50 per decision**, load 18.4 s (8 threads, Python 3.13) |
| `gliner` (legacy, PyTorch) / `gliner-onnx` (legacy, ONNX export, no PyTorch) | `[gliner]` / `[onnx]` | `--template gliner` | the fp32 ONNX export is lighter: about 399 ms per message, a ~1.5 GB model file |

```bash
pip install "petri-decide[strands-decider]"   # on CPU, install the CPU build of torch first:
                                              #   pip install torch --index-url https://download.pytorch.org/whl/cpu
petri-decide init sd-project --template strands-decider
petri-decide doctor sd-project/workflow.yaml --load-models        # downloads the model (several GB)
petri-decide calibrate sd-project/workflow.yaml sd-project/labeled.jsonl --target-accuracy 0.9
```

Prefer GLiNER2 when memory is tight:

```bash
pip install "petri-decide[gliner]"        # or [onnx] with an ONNX export, without PyTorch
petri-decide init gliner-project --template gliner
petri-decide doctor gliner-project/workflow.yaml --load-models   # downloads the model
petri-decide calibrate gliner-project/workflow.yaml gliner-project/labeled.jsonl --target-accuracy 0.9
```

To detect names and entities in the text sent to an LLM, add the built-in `token-pii`
detector (`pip install "petri-decide[token-pii]"`, ONNX, no PyTorch; `[token-pii-torch]`
for the transformers backend): see [Routing](routing.md#the-built-in-token-pii-detector-070).

Write the label descriptions and choose `tau` with the
[calibration guide](calibration.md).

## What next

- going to production: [Production](production.md);
- an error message you do not understand: [FAQ and troubleshooting](faq.md);
- every configuration key: [Configuration](configuration.md).
