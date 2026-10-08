# Exemple : vrai LLM compatible OpenAI

`workflow.yaml` est exactement ce que génère
`petri-decide init --template openai --provider scaleway` : le workflow de référence dont
l'exécutant `llm` appelle `mistral-small-3.2-24b-instruct-2506` chez Scaleway.

```bash
export SCW_SECRET_KEY=...               # jamais dans un fichier commité
petri-decide doctor examples/llm/workflow.yaml
python examples/llm/run_llm.py          # 1 requête au LLM
```

Autres serveurs : seuls trois réglages changent.

| Fournisseur | `base_url` | `model` | `api_key_env` |
|---|---|---|---|
| Scaleway | `https://api.scaleway.ai/v1` | `mistral-small-3.2-24b-instruct-2506` | `SCW_SECRET_KEY` |
| OpenAI | `https://api.openai.com/v1` | `gpt-4o-mini` | `OPENAI_API_KEY` |
| Mistral | `https://api.mistral.ai/v1` | `mistral-small-latest` | `MISTRAL_API_KEY` |
| Ollama | `http://localhost:11434/v1` | `qwen2.5:7b` | — |

Test réel (ignoré par défaut) : `PETRI_REAL_LLM=1 pytest tests/test_real_llm.py`.
