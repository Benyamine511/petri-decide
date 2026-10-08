# petri-decide

**Orchestration d'agents vérifiable.** Le contrôle est un réseau de Petri **prouvé avant
exécution** ; le routage est décidé par un classifieur local non génératif
(GLiNER2.5-Decide) derrière une porte de décision sûre ; chaque pas est audité sans
aucune donnée brute.

On ne peut pas prouver ce que dira un modèle. On peut prouver ce que le système fera
**quoi qu'il dise** : petri-decide prouve le squelette et borne tout le reste.

## Ce qui est garanti

Pour **tous** les runs possibles, quel que soit le comportement du routeur, des modèles
et des humains (`petri-decide verify`) :

- **aucun blocage** : chaque run finit dans un état final propre ;
- **terminaison** : aucune boucle infinie ;
- **budgets conservés** (`pool + used` constant) ;
- **bornes prouvées** sur le nombre de pas et sur le nombre d'**appels de modèle**,
  boucles internes des agents comprises (`max_calls`).

Et à l'exécution : routage local sans LLM, données personnelles tenues à l'écart des
routes interdites, reprise après crash, fan-out parallèle, audit sans données brutes,
provenance complète de chaque résultat.

**Hors garantie :** la qualité des réponses des modèles et la justesse du routage. Elles
se *mesurent* (`calibrate`, prédiction conforme), elles ne se prouvent pas.

## Installation

```bash
pip install petri-decide                      # cœur, aucune dépendance
pip install "petri-decide[yaml]"              # configurations YAML
pip install "petri-decide[gliner]"            # GLiNER2 via PyTorch
pip install "petri-decide[onnx]"              # GLiNER2 exporté ONNX, CPU sans PyTorch
pip install "petri-decide[pydantic-ai]"       # exécutants Pydantic AI
pip install "petri-decide[otel]"              # export OpenTelemetry
pip install "petri-decide[all]"               # yaml + pydantic + pydantic-ai + otel
```

Python ≥ 3.11.

## En une minute

```bash
petri-decide init workflow.yaml          # workflow de référence à personnaliser
petri-decide verify workflow.yaml        # preuve formelle + exemples de contrôle
petri-decide try workflow.yaml "Compare A et B et recommande la meilleure."
petri-decide run workflow.yaml demandes.jsonl --out resultats.csv --audit audit.jsonl
petri-decide audit-verify audit.jsonl    # l'audit n'a été ni modifié, ni tronqué, ni réordonné
petri-decide calibrate workflow.yaml etiquetees.jsonl --conformal --alpha 0.1 --out tri.json
```

## En Python

```python
from pydantic import BaseModel
from petri_decide import Orchestrator, OpenAICompatible, JsonlAuditSink, FileCheckpointStore


class Analyse(BaseModel):
    recommandation: str
    arguments: list[str]


orch = Orchestrator(
    "workflow.yaml",
    executors={
        "agent": lambda task: f"traité : {task.text}",
        "llm": OpenAICompatible(
            "qwen2.5:7b", base_url="http://localhost:11434/v1", output_model=Analyse
        ),
    },
    audit=JsonlAuditSink("audit.jsonl"),
    checkpoints=FileCheckpointStore("checkpoints/"),
)
result = orch.run("Compare les offres A et B et recommande la meilleure.")
result.final_state  # "deployed" | "rejected"
result.path  # ("route_llm", "run_llm", "approve")
result.output  # Analyse(...)
result.calls  # appels de modèle réellement faits (≤ borne prouvée)
```

Un run interrompu reprend au dernier pas validé : `orch.resume(run_id)`.

## Paramétrer le routage

Chaque label a un nom, une description en langage naturel (lue telle quelle par
GLiNER2, sans entraînement) et la transition qu'il déclenche :

```yaml
routing:
  name: tri
  source: request
  fallback: route_human          # confiance insuffisante → humain
  error: route_error             # entrée malformée → rejet
  tau: 0.75
  labels:
    simple:   {transition: route_simple, description: "résumé, traduction, extraction simple"}
    complexe: {transition: route_llm,    description: "comparaison, analyse, recommandation"}
    humain:   {transition: route_human,  description: "demande ambiguë ou sensible"}
  constraints:
    - {when: pii, forbid: [complexe], redirect: humain}
  router: {type: gliner, model: fastino/GLiNER2.5-multi-Decide, threads: 4}
  conformal: tri.json            # optionnel : remplace tau par une garantie de couverture
```

## Organisation du code

| Paquet | Rôle |
|---|---|
| `petri_decide.net` | réseau immuable et sémantique d'un pas, **partagée** par le moteur et la preuve |
| `petri_decide.verify` | exploration exhaustive, violations avec chemin témoin, bornes |
| `petri_decide.routing` | porte de décision, routeurs (keyword, GLiNER, ONNX), prédiction conforme |
| `petri_decide.execution` | contrat des exécutants, vue immuable, issues typées, adaptateurs LLM, secrets |
| `petri_decide.human` | une politique de revue par relecteur |
| `petri_decide.audit` | événements sans données brutes et chaînés, JSONL, SQL, OpenTelemetry, `verify_audit` |
| `petri_decide.persistence` | checkpoints et reprise après crash |
| `petri_decide.config` | chargement et validation stricte (clés inconnues refusées) |
| `petri_decide.orchestrator` | façade : `run`, `run_many`, `resume`, `verify`, `decide` |

## Documentation

| Guide | Contenu |
|---|---|
| [Concepts](docs/concepts.md) | architecture, rôles des transitions, règle d'un pas |
| [Configuration](docs/configuration.md) | référence complète des clés |
| [Routage](docs/routing.md) | porte de décision, contraintes, `tau`, prédiction conforme, routeurs |
| [Exécutants](docs/executors.md) | contrat, issues typées, `max_calls`, LLM locaux ou distants, secrets |
| [Vérification](docs/verification.md) | ce qui est prouvé, comment, et ce qui ne l'est pas |
| [Gouvernance](docs/governance.md) | audit, provenance, revues humaines |
| [Persistance](docs/persistence.md) | checkpoints, reprise, idempotence |
| [Ligne de commande](docs/cli.md) | commandes, options, codes de sortie |

Exemples exécutables : [`examples/`](examples/) (démarrage rapide, gestion de sinistres
avec fan-out parallèle, second point de décision et issues métier typées).

## Développement

```bash
pip install -e ".[dev]"
pytest --cov            # 213 tests, couverture 99 %
mypy                    # typage strict
ruff check . && ruff format --check .
```

## Limites connues

- Les routeurs GLiNER2 sont testés contre l'API réelle de `gliner2` avec des doubles :
  validez la qualité de routage sur **vos** données avec les vrais poids (`calibrate`).
- Le détecteur `pii` fourni repose sur des expressions régulières ; branchez le vôtre
  (`Orchestrator(detectors={"pii": ...})`) en production.
- Un exécutant **sans** `on_failure` sort de la preuve : son échec arrête le run
  (`RunError`). `verify` le signale.
- La reprise est *au moins une fois* : un exécutant à effet de bord externe doit être
  idempotent.
- L'espace d'états est exploré exhaustivement (limite par défaut : 200 000 états) :
  adapté aux workflows métier, pas aux réseaux non bornés.

## Licence

Apache-2.0. GLiNER2.5-Decide est un modèle de Fastino distribué sous Apache-2.0.
