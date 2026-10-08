# petri-decide

[English version](README.md) — traduction française du README ; la documentation
(`docs/`), les messages et la sortie de la ligne de commande sont en anglais depuis 0.5.0.

**Orchestration d'agents vérifiable.** Le contrôle est un réseau de Petri **prouvé avant
exécution** ; le routage est décidé par un classifieur local non génératif (GLiNER2)
derrière une porte de décision sûre ; chaque pas est audité dans une trace chaînée, sans
texte de demande ni sortie de modèle.

On ne peut pas prouver ce que dira un modèle. On peut prouver ce que le système fera
**quoi qu'il dise**.

## Installation

```bash
pip install petri-decide                 # cœur (seule dépendance : PyYAML), Python ≥ 3.11
pip install -e .                         # ou depuis une copie des sources
```

Extras : `[gliner]` (GLiNER2 local, PyTorch), `[onnx]` (GLiNER2 exporté ONNX, sans
PyTorch), `[pydantic-ai]`, `[pydantic]`, `[otel]` ; `[all]` les réunit, sauf les deux
routeurs GLiNER (lourds) : ajoutez `[gliner]` ou `[onnx]` explicitement.

## Hello world (sans clé ni modèle)

```python
from petri_decide import example_config, load

workflow = load(example_config())  # workflow de référence fourni, prouvé au chargement
result = workflow.run("Compare les offres A et B et recommande la meilleure.")
print(result.final_state, " > ".join(result.path))
```

```text
deployed route_llm > run_llm > approve
```

## Démarrage rapide

```bash
petri-decide init mon-projet                       # projet de départ commenté
petri-decide doctor mon-projet/workflow.yaml       # diagnostic : extras, clés, preuve
petri-decide verify mon-projet/workflow.yaml       # preuve formelle + exemples de contrôle
petri-decide try mon-projet/workflow.yaml "Compare A et B"
petri-decide run mon-projet/workflow.yaml mon-projet/requests.jsonl --out resultats.jsonl
```

Avec un vrai LLM compatible OpenAI (Scaleway, OpenAI, Mistral ou Ollama : seuls
`base_url`, `model` et `api_key_env` changent) :

```bash
petri-decide init mon-projet --template openai --provider scaleway
export SCW_SECRET_KEY=...                          # jamais dans un fichier commité
petri-decide doctor mon-projet/workflow.yaml
```

En Python, `load` accepte un chemin, un `dict` ou un `WorkflowConfig`, et les mêmes
options qu'`Orchestrator` :

```python
import petri_decide
from petri_decide import FileCheckpointStore, JsonlAuditSink

workflow = petri_decide.load(
    "mon-projet/workflow.yaml",
    executors={"agent": lambda task: f"traité : {task.text}"},  # une fonction suffit
    audit=JsonlAuditSink("audit.jsonl"),
    checkpoints=FileCheckpointStore("checkpoints/"),
    retention="30d",
)
result = workflow.run("Compare les offres A et B et recommande la meilleure.")
result.final_state, result.path, result.output, result.calls
```

## Ce qui est garanti

`verify` explore **tous** les runs possibles (chaque label, repli et erreur du routeur,
chaque issue des exécutants et des revues) et prouve : pas de blocage, terminaison,
budgets conservés, bornes sur le nombre de pas et d'**appels de modèle comptés**
(`net.max_calls` est aussi appliqué à l'exécution). L'orchestrateur refuse de démarrer
sinon.

Ces preuves portent sur le réseau. Un run peut encore **s'arrêter par une exception** :
entrée malformée sans transition `error` (`MalformedInput`) ou échec d'un exécutant sans
`on_failure` (`RunError`), deux cas que `verify` signale ; audit ou checkpoints en échec
(*fail-closed* : pas de traitement sans trace) ; run déjà en cours (`RunLockedError`).
Un appel de modèle fait par du code maison sans `task.charge()` / `task.record()` n'est
pas compté.

À l'exécution : routage local sans LLM ; routes interdites quand un détecteur se
déclenche (`pii` repère e-mails, téléphones, IBAN, NIR et cartes par expressions
régulières et sommes de contrôle, pas les noms ni les adresses) ; reprise après crash
(pas interrompu rejoué : *au moins une fois*) ; un seul run actif par `run_id` ; audit
sans texte ni sortie de modèle, chaîné et vérifiable (`petri-decide audit-verify`, HMAC
avec `PETRI_AUDIT_KEY`).

**Hors garantie :** la qualité des réponses et la justesse du routage, qui se
*mesurent* (`calibrate`, prédiction conforme). Détails et limites :
[Vérification](docs/verification.md), [Production](docs/production.md).

## Documentation

| Guide | Contenu |
|---|---|
| [Premiers pas](docs/getting-started.md) | du hello world à un projet avec LLM, pas à pas |
| [Production](docs/production.md) | clés, audit signé, verrous, rétention, calibration, supervision, limites |
| [Migration 0.5](docs/migration-0.5.md) · [Migration 0.4](docs/migration-0.4.md) | changements de comportement et comment s'adapter |
| [FAQ et dépannage](docs/faq.md) | messages d'erreur courants et solutions |
| [Concepts](docs/concepts.md) | architecture, rôles des transitions, règle d'un pas |
| [Configuration](docs/configuration.md) | référence complète des clés |
| [Routage](docs/routing.md) · [Calibration](docs/calibration.md) | porte de décision, contraintes, `tau`, GLiNER, conforme |
| [Exécutants](docs/executors.md) | fonctions, LLM compatibles OpenAI, Pydantic AI, erreurs HTTP |
| [Vérification](docs/verification.md) | ce qui est prouvé, et ce qui ne l'est pas |
| [Gouvernance](docs/governance.md) | audit, provenance, revues humaines |
| [Persistance](docs/persistence.md) | checkpoints, reprise, rétention, Windows |
| [Ligne de commande](docs/cli.md) | toutes les commandes et options |
| [Référence de l'API](docs/api.md) | chaque objet public : signature et rôle (générée depuis le code) |

Exemples : [`examples/`](examples/) (hello world, LLM réel, démarrage rapide, sinistres
avec fan-out parallèle). Historique : [CHANGELOG](CHANGELOG.md).

## Contribuer

Installation de développement, contrôles et conventions : [CONTRIBUTING](CONTRIBUTING.md).
Failles de sécurité : [SECURITY](SECURITY.md). Code de conduite : [CODE_OF_CONDUCT](CODE_OF_CONDUCT.md).

## Licence

Apache-2.0. GLiNER2.5-Decide est un modèle de Fastino distribué sous Apache-2.0.
