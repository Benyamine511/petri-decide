# Exécutants

## Contrat

Un exécutant est un appelable `(TaskView) -> sortie` :

| L'exécutant… | Le réseau tire… |
|---|---|
| renvoie une valeur | la transition elle-même (succès) |
| renvoie `Outcome("nom", valeur)` | l'issue déclarée dans `outcomes` |
| lève `ExecutionError` (ou toute exception) | `on_failure` ; sans `on_failure` : `RunError` |

`TaskView` est **en lecture seule** : `text`, `data`, `output` (dernière sortie),
`outputs` (par transition), `errors` (échecs précédents), `run_id`, `transition`,
`max_calls`. Plusieurs exécutants peuvent tourner en parallèle : aucun ne peut modifier
l'état partagé. Pour écrire dans `task.data`, déclarez `store: cle` sur la transition.

## `max_calls` : la borne qui couvre les boucles internes

Chaque exécution a un budget d'appels de modèle (`max_calls`, défaut 1). `verify` en
déduit une borne prouvée sur tout le run, comparée à `net.max_calls`.

- `OpenAICompatible` : exactement un appel par exécution ;
- `PydanticAIExecutor` : `UsageLimits(request_limit=max_calls)` ; un agent avec outils
  ne peut pas dépasser la borne ;
- exécutant maison : appelez `task.charge()` avant chaque appel de modèle, la borne est
  alors appliquée (`BudgetExceeded` au-delà). Mettez `max_calls: 0` pour du code pur.

## Aucune reprise cachée

Les reprises passent par le réseau (voir les budgets dans [Concepts](concepts.md)). Les
échecs précédents sont transmis : `task.errors`, et les exécutants fournis les ajoutent
au prompt pour que le modèle se corrige.

## LLM compatible OpenAI (local ou distant)

```python
OpenAICompatible(
    "qwen2.5:7b",
    base_url="http://localhost:11434/v1",  # Ollama, vLLM, TGI...
    output_model=Analyse,
    json_mode=True,
    api_key_env="MON_API_KEY",
)
```

Sans dépendance (`urllib`). Avec `output_model` (un `BaseModel` Pydantic), la réponse est
validée ; une sortie non conforme lève `ExecutionError` avec les champs fautifs.

## Pydantic AI

```python
PydanticAIExecutor(
    "qwen2.5:7b",
    base_url="http://localhost:11434/v1",
    output_type=Analyse,
    instructions="...",
    tools=[mon_outil],
)
```

`retries=0` est imposé à l'agent : toutes les reprises passent par le réseau. Un objet
modèle Pydantic AI peut aussi être passé directement.

## Fonction Python

```yaml
executors:
  scoring: {type: python, callable: "mes_regles:score"}   # mes_regles.py à côté du YAML
```

## Secrets

- une clé n'apparaît jamais dans `repr`, les erreurs ou l'audit ;
- `api_key_env` est relu à chaque appel (rotation sans redémarrage) ;
- le modèle ne voit jamais la clé.

En secteur régulé, ne donnez **aucune** clé au processus : pointez `base_url` vers un
*credential broker* (proxy qui injecte la clé à la sortie, par exemple Infisical Agent
Vault ou une passerelle d'agents) et laissez `api_key_env` vide. C'est le modèle « proxy »
du brouillon IETF CB4A.
