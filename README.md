# petri-decide

**Orchestration d'agents vérifiable.** Le contrôle est un réseau de Petri **prouvé avant
exécution** ; le routage est décidé par un classifieur local non génératif
(GLiNER2.5-Decide) derrière une porte de décision sûre ; chaque pas est audité, sans
texte de demande ni sortie de modèle, dans une trace chaînée vérifiable.

On ne peut pas prouver ce que dira un modèle. On peut prouver ce que le système fera
**quoi qu'il dise** : petri-decide prouve le squelette et borne tout le reste.

## Ce qui est garanti

`petri-decide verify` explore **tous** les runs possibles du réseau, en énumérant chaque
issue du routeur (chaque label, repli et erreur), de chaque exécutant (succès, issues
typées, échec) et de chaque revue humaine. Il prouve, et `Orchestrator` refuse par défaut
de démarrer sinon :

- **pas de blocage** : un run qui va au bout finit toujours dans un état final propre ;
- **terminaison** : aucune boucle infinie ;
- **budgets conservés** (`pool + used` constant) ;
- **bornes** sur le nombre de pas (`max_fires`) et sur le nombre d'**appels de modèle
  comptés** (`max_calls`), boucles internes des agents comprises pour les exécutants
  fournis. `net.max_calls` est en plus appliqué pendant l'exécution.

Ces preuves portent sur le réseau. Un run peut encore **s'arrêter par une exception**,
sans état final : entrée malformée sur un point sans transition `error`
(`MalformedInput`) ou échec d'un exécutant sans `on_failure` (`RunError`) — deux cas que
`verify` signale par un avertissement —, destination d'audit ou stockage de checkpoints
en échec (*fail-closed* : pas de traitement sans trace), run déjà en cours
(`RunLockedError`). Un routeur en panne ou un hook qui lève ne l'arrêtent pas (repli,
événement tracé). Un appel de modèle fait par du code maison sans `task.charge()` /
`task.record()` n'est pas compté, donc pas borné.

Et à l'exécution : routage local sans LLM ; routes interdites dès qu'un détecteur se
déclenche (la protection vaut ce que vaut le détecteur : `pii` intégré repère e-mails,
même masqués, téléphones, IBAN, NIR et cartes par expressions régulières et sommes de
contrôle, pas toutes les données personnelles : ni noms, ni adresses postales) ; reprise après crash (le pas interrompu est rejoué : *au moins une
fois*) et un seul run actif par `run_id` ; fan-out parallèle ; audit sans texte de
demande ni sortie de modèle, chaîné et vérifiable (`petri-decide audit-verify`, HMAC avec
`PETRI_AUDIT_KEY`) ; provenance de chaque résultat.

**Hors garantie :** la qualité des réponses des modèles et la justesse du routage. Elles
se *mesurent* (`calibrate`, prédiction conforme), elles ne se prouvent pas.

## Installation

```bash
pip install petri-decide                      # cœur, aucune dépendance
pip install "petri-decide[yaml]"              # configurations YAML
pip install "petri-decide[gliner]"            # GLiNER2 local (gliner2[local] : PyTorch, transformers)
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
- Le détecteur `pii` fourni repose sur des expressions régulières et des sommes de
  contrôle (voir `docs/routing.md`) ; il ne voit ni noms, ni adresses, ni numéros écrits
  en lettres. Branchez le vôtre (`Orchestrator(detectors={"pii": ...})`) en production.
- Un exécutant **sans** `on_failure` sort de la preuve : son échec arrête le run
  (`RunError`). `verify` le signale.
- La reprise est *au moins une fois* : un exécutant à effet de bord externe doit être
  idempotent.
- L'espace d'états est exploré exhaustivement (limite par défaut : 200 000 états) :
  adapté aux workflows métier, pas aux réseaux non bornés.

## Licence

Apache-2.0. GLiNER2.5-Decide est un modèle de Fastino distribué sous Apache-2.0.
