# Example: real OpenAI-compatible LLM

`workflow.yaml` is exactly what `petri-decide init --template openai --provider scaleway`
generates: the reference workflow whose `llm` executor calls
`mistral-small-3.2-24b-instruct-2506` at Scaleway.

```bash
export SCW_SECRET_KEY=...               # never in a committed file
petri-decide doctor examples/llm/workflow.yaml
python examples/llm/run_llm.py          # 1 request to the LLM
```

Other servers: only three settings change.

| Provider | `base_url` | `model` | `api_key_env` |
|---|---|---|---|
| Scaleway | `https://api.scaleway.ai/v1` | `mistral-small-3.2-24b-instruct-2506` | `SCW_SECRET_KEY` |
| OpenAI | `https://api.openai.com/v1` | `gpt-4o-mini` | `OPENAI_API_KEY` |
| Mistral | `https://api.mistral.ai/v1` | `mistral-small-latest` | `MISTRAL_API_KEY` |
| Ollama | `http://localhost:11434/v1` | `qwen2.5:7b` | — |

Real test (skipped by default): `PETRI_REAL_LLM=1 pytest tests/test_real_llm.py`.
