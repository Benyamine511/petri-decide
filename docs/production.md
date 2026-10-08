# Mise en production

Liste de contrôle, puis le détail de chaque point. `petri-decide doctor workflow.yaml`
vérifie automatiquement ceux qui peuvent l'être sans réseau.

| Point | À faire |
|---|---|
| Clés d'API | `api_key_env: NOM` dans le workflow, valeur dans l'environnement (gestionnaire de secrets) |
| Revues humaines | remplacer `approve_all` par une vraie politique |
| Audit | `JsonlAuditSink` (ou SQL) + `PETRI_AUDIT_KEY` : chaîne signée, `audit-verify` régulier |
| Reprise | `FileCheckpointStore` sur un disque local (ou un stockage maison) |
| Rétention | `retention="30d"` ou `purge` planifié ; `keep_finished_data=False` si possible |
| Routage | GLiNER calibré sur vos données, idéalement prédiction conforme |
| Délais | `timeout` (60 s par défaut, délai total de l'appel) adapté à vos modèles |
| Supervision | `OtelObserver` + vos alertes sur `execution_failed` et les replis |

## Clés d'API

Un workflow ne contient **jamais** de clé : seulement le nom de la variable qui la porte
(`api_key_env: SCW_SECRET_KEY`). La valeur est relue à chaque appel (rotation sans
redémarrage), enveloppée dans `Secret` (jamais affichée par `repr`, les journaux ou
l'audit), et les messages d'erreur ne citent que le nom de la variable. Une variable
déclarée mais absente lève `ExecutionError` **avant** tout envoi (« aucune requête
envoyée ») ; `doctor` le signale dès l'installation. `.env.example` (créé par `init`) ne
contient que des noms ; `.env` est exclu par `.gitignore`. En Python, préférez
`api_key_env=` à `api_key=` ; si vous passez la clé directement, enveloppez-la :
`api_key=Secret(valeur)`.

Erreurs d'authentification expliquées : `HTTP 401` (clé absente ou refusée), `HTTP 403`
(clé invalide chez Scaleway, ou droits insuffisants), voir
[Exécutants](executors.md#erreurs-http-expliquées).

## Revues humaines

`approve_all` approuve tout : ce n'est pas une revue. `verify` et `doctor` l'avertissent ;
`petri-decide run` refuse l'approbation **implicite** (relecteur absent de `humans`) sans
`--allow-approve-all`. En production : `interactive` (terminal), `reject_if_matches`, ou
votre politique (`Orchestrator(human={"default": ma_politique})`, toute fonction
`ma_politique(task) -> bool`, par exemple adossée à une file de validation). Voir
[Gouvernance](governance.md).

## Audit signé

```bash
export PETRI_AUDIT_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
petri-decide run workflow.yaml demandes.jsonl --audit audit.jsonl
petri-decide audit-verify audit.jsonl          # code 1 si modifié, tronqué, réordonné
```

Sans clé, la chaîne est un SHA-256 : elle détecte une altération accidentelle, pas une
falsification par quelqu'un qui réécrit tout le fichier. Avec `PETRI_AUDIT_KEY` (16
caractères aléatoires au moins), chaque événement est signé (HMAC-SHA256) ; la clé
n'est jamais écrite dans l'audit ni dans les journaux. Conservez-la dans un
gestionnaire de secrets, séparément des fichiers d'audit. L'audit est *fail-closed* :
si la destination échoue, le run s'arrête avant d'appeler l'exécutant. `JsonlAuditSink`
synchronise chaque ligne sur disque (`fsync`) par défaut.

## Reprise, verrous et concurrence

`FileCheckpointStore("checkpoints/")` sauvegarde l'état après chaque pas (écriture
atomique et synchronisée) ; `resume(run_id)` reprend au dernier pas validé (le pas
interrompu est rejoué : *au moins une fois*, rendez idempotents les effets de bord).
Un seul processus à la fois exécute un `run_id` donné : verrou du système (`flock` sous
POSIX, `msvcrt.locking` sous Windows), rendu automatiquement si le processus meurt ; un
second `run`/`resume` concurrent lève `RunLockedError` en nommant le détenteur. Le
dossier doit être sur un système de fichiers qui transmet les verrous (disque local,
NFSv4 ; certains montages SMB ne le font pas). `run_many(..., concurrency=4)` et
`run --concurrency N` exécutent plusieurs runs en parallèle dans un processus.

## Rétention

Un checkpoint contient le texte de la demande et les sorties **en clair**.

```python
import petri_decide
from petri_decide import FileCheckpointStore

petri_decide.load("workflow.yaml", checkpoints=FileCheckpointStore("ck/"), retention="30d")
```

purge, après chaque run (au plus une fois par minute), les checkpoints de runs terminés
plus vieux que 30 jours ; ou planifiez `petri-decide purge ck/ --older-than 30d`.
`keep_finished_data=False` efface les données brutes dès la fin du run. L'audit, lui, ne
contient que des empreintes.

## Calibration du routage

Mesurez le routage sur **vos** demandes : jeux étiquetés disjoints, `calibrate
--target-accuracy`, contrôle séparé, puis idéalement la prédiction conforme
(`--conformal --alpha 0.05`), qui garantit la couverture au lieu de l'estimer.
Recalibrez à chaque changement de modèle, de descriptions ou de type de demandes.
Démarche complète : [Guide de calibration](calibration.md).

## Délais et erreurs des modèles

`timeout` (défaut 60 s) est le délai **total** d'un appel d'exécutant LLM, réessais et
outils compris ; `timeout: null` le désactive. Un dépassement lève `ExecutionError`
(« délai total dépassé »), que le réseau traite comme tout échec (`on_failure`, reprise
budgétée, revue humaine). Les codes HTTP courants (401, 403, 404, 422, 429, 5xx) sont
traduits en messages qui disent quoi vérifier, sans recopier la réponse du serveur.

## Supervision (OpenTelemetry)

```python
import petri_decide
from petri_decide import JsonlAuditSink, OtelObserver

workflow = petri_decide.load("workflow.yaml", audit=[JsonlAuditSink("audit.jsonl"), OtelObserver()])
```

`OtelObserver` (extra `[otel]`) émet un span par événement d'audit (attributs scalaires,
sans données brutes) via le `TracerProvider` que votre application configure
(`opentelemetry-sdk` + exportateur OTLP). Alertes utiles : taux d'`execution_failed`,
part de replis (`reason` `below_tau`, redirections par contrainte), durée des runs, `RunLockedError`.

## Logging

petri-decide logs through the standard `logging` module, under the `petri_decide`
logger (and its children such as `petri_decide.routing.gliner`). The package only
installs a `logging.NullHandler`: nothing is printed unless your application configures
logging. To see the library's warnings (for example an INT8 GLiNER export, or a GLiNER
point whose `max_chars` is high):

```python
import logging

logging.basicConfig(level=logging.WARNING)
logging.getLogger("petri_decide").setLevel(logging.INFO)
```

Log records never contain request texts or model outputs, only configuration names and
paths, like error messages.

## Windows

Pris en charge (testé en CI sur `windows-latest`) avec les mêmes garanties, sauf la
synchronisation du dossier après renommage, qui n'existe pas sous Windows. Détails :
[Persistance](persistence.md#windows).

## Limites connues

- La qualité des réponses et la justesse du routage se mesurent, elles ne se prouvent
  pas. Les routeurs GLiNER sont testés avec des doubles et un export ONNX réel :
  validez sur vos données avec les vrais poids.
- Le détecteur `pii` intégré (expressions régulières et sommes de contrôle) ne voit ni
  noms, ni adresses postales, ni numéros écrits en lettres : branchez le vôtre
  (`Orchestrator(detectors={"pii": ...})`).
- Un exécutant **sans** `on_failure` sort de la preuve : son échec arrête le run
  (`RunError`), ce que `verify` signale.
- Un appel de modèle fait par du code maison sans `task.charge()` / `task.record()`
  n'est pas compté, donc pas borné.
- La reprise est *au moins une fois* ; le chaînage d'audit est par run (supprimer un run
  entier d'un fichier ne se voit pas dans le fichier seul).
- L'espace d'états est exploré exhaustivement (200 000 états par défaut) : adapté aux
  workflows métier, pas aux réseaux non bornés.
