# Examples

| Example | Shows |
|---|---|
| `hello.py` | hello world in 7 lines, no key, no model (`load` + `example_config`) |
| `llm/` | real OpenAI-compatible LLM (Scaleway by default; OpenAI, Mistral, Ollama) |
| `quickstart.py` + `workflow.yaml` | reference workflow, Python executors, budgeted retry, audit |
| `claims/` | parallel fan-out, fan-in with degraded branches, second decision point, typed business outcome, one reviewer per level |
| `idempotency/payment.py`, `idempotency/send_email.py` | external effects executed once: idempotency key, receipts (`Idempotent`), unknown outcome routed to a reconciliation state |
| `labeled.jsonl`, `labeled_eval.jsonl` | calibration (`tau` and conformal) |
| `requests.jsonl` | input of `petri-decide run` |

The example requests and the routing data (labels, descriptions, keywords) are French:
the routing measurements of the documentation were made on French requests.

```bash
python examples/hello.py
python examples/llm/run_llm.py        # requires SCW_SECRET_KEY (1 request)
python examples/quickstart.py
python examples/claims/run_claims.py
python examples/idempotency/payment.py
python examples/idempotency/send_email.py
petri-decide verify examples/claims/claims.yaml
petri-decide calibrate examples/workflow.yaml examples/labeled.jsonl --conformal --alpha 0.2 \
    --out /tmp/tri.json --eval examples/labeled_eval.jsonl
```
