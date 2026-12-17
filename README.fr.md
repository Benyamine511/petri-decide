# petri-decide

[English version](https://github.com/Benyamine511/petri-decide/blob/main/README.md) — traduction française du README ; la documentation
(`docs/`), les messages et la sortie de la ligne de commande sont en anglais depuis 0.5.0.

**Orchestration d'agents vérifiable.** Le contrôle est un réseau de Petri **prouvé avant
exécution** ; le routage est décidé par un classifieur local non génératif (Strands Decider 2B, ou
GLiNER2) derrière une porte de décision sûre ; chaque pas est audité dans une trace chaînée, sans
texte de demande ni sortie de modèle.

On ne peut pas prouver ce que dira un modèle. On peut prouver ce que le système fera
**quoi qu'il dise**.

## Installation

```bash
pip install petri-decide                 # cœur (seule dépendance : PyYAML), Python ≥ 3.11
pip install -e .                         # ou depuis une copie des sources
```

Extras (ceux des modèles locaux sont lourds et absents de `[all]`, qui réunit `[pydantic]`,
`[pydantic-ai]` et `[otel]`) :

- `[strands-decider]` : le routeur `strands-decider` (Strands Decider 2B, PyTorch), routeur
  local recommandé depuis 0.8.0. **Lourd sur CPU** : poids en fp32, mesuré 9,64 Go de
  mémoire au pic et 707 ms (médiane) par décision (8 threads, Python 3.13) ; prévoyez-le ou
  utilisez un GPU.
- `[gliner]` (GLiNER2, PyTorch) et `[onnx]` (GLiNER2 exporté ONNX, sans PyTorch) : les
  routeurs historiques, toujours pris en charge ; l'export ONNX fp32 est le plus léger
  (environ 399 ms par message, fichier de modèle d'environ 1,5 Go, mesurés).
- `[token-pii]` (ONNX int8, sans PyTorch) et `[token-pii-torch]` (transformers) : le
  détecteur `token-pii` pour les noms et entités.
- `[pydantic-ai]` (`pydantic-ai-slim[openai] >= 2.64`), `[pydantic]`, `[otel]`.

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
petri-decide init my-project                       # projet de départ commenté
petri-decide doctor my-project/workflow.yaml       # diagnostic : extras, clés, preuve
petri-decide verify my-project/workflow.yaml       # preuve formelle + exemples de contrôle
petri-decide try my-project/workflow.yaml "Compare A et B"
petri-decide run my-project/workflow.yaml my-project/requests.jsonl --out resultats.jsonl --allow-approve-all
```

Avec un vrai LLM compatible OpenAI (Scaleway, OpenAI, Mistral ou Ollama : seuls
`base_url`, `model` et `api_key_env` changent) :

```bash
petri-decide init my-project --template openai --provider scaleway
export SCW_SECRET_KEY=...                          # jamais dans un fichier commité
petri-decide doctor my-project/workflow.yaml
```

En Python, `load` accepte un chemin, un `dict` ou un `WorkflowConfig`, et les mêmes
options qu'`Orchestrator` :

```python
import petri_decide
from petri_decide import FileCheckpointStore, JsonlAuditSink

workflow = petri_decide.load(
    "my-project/workflow.yaml",
    executors={"agent": lambda task: f"traité : {task.text}"},  # garde de sortie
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
déclenche (`pii` : e-mails, téléphones, IBAN, NIR, cartes, adresses, dates de naissance,
par expressions régulières et sommes de contrôle, **pas les noms** : ajoutez
[`token-pii`](https://github.com/Benyamine511/petri-decide/blob/main/docs/routing.md#the-built-in-token-pii-detector-070)
ou `gliner-entities`) ; une **garde de sortie** sur chaque exécutant, fonctions
comprises, contrôle le texte, les données et les sorties à envoyer (un drapeau n'envoie
rien ; le code local déclare `sends_to_llm = False`) ; reprise après crash (*au moins
une fois*) ; un run actif par `run_id` ; audit sans texte ni sortie de modèle, chaîné et
vérifiable (`petri-decide audit-verify`, HMAC avec `PETRI_AUDIT_KEY`).

**Hors garantie :** la qualité des réponses et la justesse du routage, qui se
*mesurent* (`calibrate`, prédiction conforme). Détails et limites :
[Vérification](https://github.com/Benyamine511/petri-decide/blob/main/docs/verification.md), [Production](https://github.com/Benyamine511/petri-decide/blob/main/docs/production.md).

## Documentation

| Guide | Contenu |
|---|---|
| [Premiers pas](https://github.com/Benyamine511/petri-decide/blob/main/docs/getting-started.md) | du hello world à un projet avec LLM, pas à pas |
| [Production](https://github.com/Benyamine511/petri-decide/blob/main/docs/production.md) | clés, audit signé, verrous, rétention, calibration, supervision, limites |
| [Migration 0.9](https://github.com/Benyamine511/petri-decide/blob/main/docs/migration-0.9.0.md) · [Migration 0.8](https://github.com/Benyamine511/petri-decide/blob/main/docs/migration-0.8.0.md) · [Migration 0.7](https://github.com/Benyamine511/petri-decide/blob/main/docs/migration-0.7.0.md) · [Migration 0.6](https://github.com/Benyamine511/petri-decide/blob/main/docs/migration-0.6.0.md) · [Migration 0.5](https://github.com/Benyamine511/petri-decide/blob/main/docs/migration-0.5.md) · [Migration 0.4](https://github.com/Benyamine511/petri-decide/blob/main/docs/migration-0.4.md) | changements de comportement et comment s'adapter |
| [FAQ et dépannage](https://github.com/Benyamine511/petri-decide/blob/main/docs/faq.md) | messages d'erreur courants et solutions |
| [Concepts](https://github.com/Benyamine511/petri-decide/blob/main/docs/concepts.md) | architecture, rôles des transitions, règle d'un pas |
| [Configuration](https://github.com/Benyamine511/petri-decide/blob/main/docs/configuration.md) | référence complète des clés |
| [Routage](https://github.com/Benyamine511/petri-decide/blob/main/docs/routing.md) · [Calibration](https://github.com/Benyamine511/petri-decide/blob/main/docs/calibration.md) | porte de décision, contraintes, `tau`, GLiNER, conforme |
| [Exécutants](https://github.com/Benyamine511/petri-decide/blob/main/docs/executors.md) | fonctions, LLM compatibles OpenAI, Pydantic AI, erreurs HTTP |
| [Vérification](https://github.com/Benyamine511/petri-decide/blob/main/docs/verification.md) | ce qui est prouvé, et ce qui ne l'est pas |
| [Gouvernance](https://github.com/Benyamine511/petri-decide/blob/main/docs/governance.md) | audit, provenance, revues humaines |
| [Persistance](https://github.com/Benyamine511/petri-decide/blob/main/docs/persistence.md) | checkpoints, reprise, rétention, Windows |
| [Ligne de commande](https://github.com/Benyamine511/petri-decide/blob/main/docs/cli.md) | toutes les commandes et options |
| [Référence de l'API](https://github.com/Benyamine511/petri-decide/blob/main/docs/api.md) | chaque objet public : signature et rôle (générée depuis le code) |

Exemples : [`examples/`](https://github.com/Benyamine511/petri-decide/tree/main/examples) (hello world, LLM réel,
démarrage rapide, sinistres avec fan-out parallèle).
Historique : [CHANGELOG](https://github.com/Benyamine511/petri-decide/blob/main/CHANGELOG.md).

## Contribuer

Bogues et questions : [issues](https://github.com/Benyamine511/petri-decide/issues) (en anglais de préférence).
Installation de développement, contrôles et conventions : [CONTRIBUTING](https://github.com/Benyamine511/petri-decide/blob/main/CONTRIBUTING.md).
Failles de sécurité (en privé) : [SECURITY](https://github.com/Benyamine511/petri-decide/blob/main/SECURITY.md).
Code de conduite : [CODE_OF_CONDUCT](https://github.com/Benyamine511/petri-decide/blob/main/CODE_OF_CONDUCT.md).

## Licence

Apache-2.0. Strands Decider 2B (Strands Agents) et GLiNER2.5-Decide (Fastino) sont des
modèles distribués sous Apache-2.0.
