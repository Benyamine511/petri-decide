# Exemples

| Exemple | Montre |
|---|---|
| `hello.py` | hello world en 7 lignes, sans clé ni modèle (`load` + `example_config`) |
| `llm/` | vrai LLM compatible OpenAI (Scaleway par défaut ; OpenAI, Mistral, Ollama) |
| `quickstart.py` + `workflow.yaml` | workflow de référence, exécutants Python, reprise budgétée, audit |
| `claims/` | fan-out parallèle, fan-in avec branches dégradées, second point de décision, issue métier typée, un relecteur par niveau |
| `labeled.jsonl`, `labeled_eval.jsonl` | calibration (`tau` et conforme) |
| `requests.jsonl` | entrée de `petri-decide run` |

```bash
python examples/hello.py
python examples/llm/run_llm.py        # demande SCW_SECRET_KEY (1 requête)
python examples/quickstart.py
python examples/claims/run_claims.py
petri-decide verify examples/claims/claims.yaml
petri-decide calibrate examples/workflow.yaml examples/labeled.jsonl --conformal --alpha 0.2 \
    --out /tmp/tri.json --eval examples/labeled_eval.jsonl
```
