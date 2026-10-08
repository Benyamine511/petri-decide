# Migrer vers 0.4

Trois étapes : de 0.4.1 à 0.4.2 et de 0.4.0 à 0.4.1 (correctifs), puis, si vous venez de
0.3.0, de 0.3.0 à 0.4.0.

## De 0.4.1 à 0.4.2

**Aucune rupture, aucune action requise.** 0.4.2 corrige l'import sous Python 3.11
(`import petri_decide` échouait en 0.4.1 avec « mutable default … for field detectors ») ;
sous 3.12 et 3.13 le comportement est identique. API, format YAML, valeurs par défaut,
sorties de la CLI et événements d'audit sont inchangés : le reste de la version porte sur
la qualité du code et la documentation. Les calibrations et checkpoints de 0.4.1 restent
valides.

## De 0.4.0 à 0.4.1

0.4.1 corrige quatre défauts trouvés par un benchmark réel. API Python conservée (seuls
des arguments et des clés ont été ajoutés). Ce qui peut demander une action :

| Changement | Que faire |
|---|---|
| La calibration (`calibrate`, `--conformal`, `--eval`, `calibrate_conformal`, `sweep_tau`, `evaluate_gate`) mesure le **routeur seul** : détecteurs et contraintes ne sont plus appliqués aux exemples étiquetés | **recalibrer** : relancez `petri-decide calibrate … --conformal` (et le balayage de `tau`) sur un point qui a des `constraints` ; les seuils changent (un fichier calibré en 0.4.0 pouvait avoir `qhat = 1`, donc tout au repli). Sans contrainte, les résultats sont identiques |
| Mode conforme : un message dont **toutes** les routes sont interdites sort avec la raison `all_forbidden` (comme en mode `tau`), et non plus `conformal_empty` (ni `conformal_undercalibrated`) ; la transition (repli) ne change pas | si vos tableaux de bord ou requêtes d'audit comptent `conformal_empty`, ajoutez `all_forbidden` (repli imposé par une règle, et non par l'incertitude) |
| Few-shot GLiNER explicite : les `examples` ne sont plus injectés dans le prompt du routeur `gliner` (PyTorch) sauf `router.few_shot: true` ; `gliner-onnx` les transmet aussi avec `few_shot: true` (il les ignorait en silence) | routeur `gliner` avec `examples` : les probabilités changent, **recalibrez** (ou mettez `few_shot: true` pour garder exactement le comportement 0.4.0) ; `gliner-onnx` : rien (comportement par défaut inchangé) ; un runtime ONNX sans `examples` + `few_shot: true` est refusé |
| Nouvelle clé racine `detectors` et routeur `type: python` : un détecteur ou un routeur maison se déclare dans le YAML (la CLI l'accepte) | rien ; pour utiliser un détecteur maison avec la CLI, déclarez-le (`detectors: {nom: {class: "module:Classe", options: {...}}}`) |

## De 0.3.0 à 0.4.0

0.4.0 regroupe les corrections de 0.3.1 (jamais publiée) et la phase « facilité
d'usage ». L'API Python publique est conservée : aucun nom n'a été retiré, les anciens
noms de réglages restent des alias. Les changements ci-dessous peuvent toutefois
modifier le comportement d'un projet existant ; chacun a un chemin de migration. Le
détail figure dans le [CHANGELOG](../CHANGELOG.md).

## En bref

1. `pip install -U petri-decide` (PyYAML est désormais installé d'office).
2. `petri-decide doctor workflow.yaml` puis `petri-decide verify workflow.yaml`.
3. Lisez les sections qui vous concernent ci-dessous.

## Installation

| Changement | Que faire |
|---|---|
| PyYAML devient une dépendance du cœur | rien ; l'extra `[yaml]` reste accepté |

## Configuration

| Changement | Que faire |
|---|---|
| Clé en double dans un fichier YAML/JSON → `ConfigError` (était : dernière valeur gardée) | supprimer le doublon (le message donne les lignes) |
| `redirect` vers un label interdit par une contrainte du point → `ConfigError` | choisir un `redirect` autorisé |
| Conflit `store` (deux exécutants d'un même lot parallèle, même clé) : `VerificationError` au démarrage ; refusé **dès le chargement** (`ConfigError`) quand il est certain | clés `store` distinctes ou `net.parallel: false` ; attraper `PetriDecideError` couvre les deux |
| Nom de réglage **et** son alias donnés ensemble (`instructions` + `system`…) → `ConfigError` | n'en garder qu'un (de préférence le nouveau nom) |
| Configuration `dict` contenant un objet non sérialisable → `ConfigError` | n'y mettre que des valeurs JSON/YAML |
| Module local importé tard (dans une fonction) depuis un module de configuration | faire les imports en tête de fichier |

## Exécutants LLM

| Changement | Que faire |
|---|---|
| `PydanticAIExecutor` : `timeout` = délai **total** de l'appel, **60 s par défaut** (avant : aucun) | `timeout=None` (YAML `timeout: null`) pour l'ancien comportement, ou une valeur plus grande ; délai par requête : `settings={"timeout": …}` |
| `OpenAICompatible` : `timeout` (60 s) borne la durée **totale** (avant : par opération de socket) ; réponse limitée à 10 Mio | augmenter `timeout` pour un modèle lent ; `max_response_bytes=` si besoin ; `timeout=None` accepté |
| Variable `api_key_env` absente ou vide → `ExecutionError` avant tout envoi (avant : requête anonyme, ou clé `"none"` pour Pydantic AI) | définir la variable ; un serveur local sans clé se déclare **sans** `api_key_env` |
| `PydanticAIExecutor` : `api_key`/`api_key_env` avec un fournisseur non OpenAI → `ConfigError` | laisser le fournisseur lire sa propre variable |
| Plus de réessai caché du SDK OpenAI (`max_retries=0`) ; toutes les requêtes comptées dans `calls` | gérer les réessais par le réseau (`on_failure`, reprise budgétée) |
| Messages d'erreur HTTP réécrits (`HTTP 401 depuis … : …`), sans le corps de la réponse | adapter les scripts qui analysaient l'ancien texte |
| Noms communs : `instructions`, `output_type`, `settings` (anciens : `system`, `output_model`, `extra_body`) | aucun (alias conservés) ; préférez les nouveaux noms |

## Exécution et routage

| Changement | Que faire |
|---|---|
| `task.data`, `task.output`, `task.outputs` profondément en lecture seule (`TypeError`) | copier (`copy.deepcopy`, `dict(...)`) avant de modifier ; écrire via `store` |
| Routeur qui lève pendant un run → repli (`router_error`) ; hook qui lève → `hook_failed`, le run continue | rien ; surveillez ces raisons dans l'audit |
| Probabilité nulle jamais routée automatiquement, même avec `tau: 0` | rien |
| Prédiction conforme : label sous-calibré ou interdit → repli | recalibrer avec assez d'exemples (`calibrate --conformal`) |
| `net.max_calls` appliqué aussi à l'exécution (`BudgetExceeded`) | rien pour un réseau vérifié |
| Détecteur `pii` élargi (plus de textes signalés) | vérifier vos contraintes sur vos données |

## Checkpoints et reprise

| Changement | Que faire |
|---|---|
| Un modèle Pydantic n'est restauré que depuis une liste blanche (plus d'import arbitraire) | rien si la classe est la sortie d'un exécutant (`output_type` **ou annotation de retour**, nouveau en 0.4) ; sinon `Orchestrator(checkpoint_models=[Classe])` |
| Nouveaux marqueurs `__petri__` (tuples, ensembles…) : un lecteur 0.3.0 ne relit pas un checkpoint 0.4 | ne pas revenir en arrière avec des checkpoints en cours ; les checkpoints 0.3.0 restent lisibles |
| Un seul run actif par `run_id` (`RunLockedError`) ; fichier `<run_id>.lock` pendant le run | rien ; ne lancez pas deux fois le même `run_id` |
| `run_id` refuse `CON`, `NUL`, `COM1`… (noms réservés par Windows) | renommer ces identifiants |

## Audit

| Changement | Que faire |
|---|---|
| Nouveaux champs `prev_hash`, `hash` ; HMAC si `PETRI_AUDIT_KEY` (16 caractères au moins) | ajouter les colonnes à votre table SQL ; vérifier avec `audit-verify` |
| Nouveaux événements `execution_started`, `hook_failed` ; `seq` décalés, sauts possibles après reprise | adapter les outils qui comptent les événements |
| `JsonlAuditSink` synchronise chaque ligne (`fsync`) | `fsync=False` pour l'ancien comportement |
| `resume` refuse une clé d'audit différente de celle du run | garder la même clé pendant la vie d'un run |

## Ligne de commande

| Changement | Que faire |
|---|---|
| `run`/`resume` refusent l'approbation automatique **implicite** (relecteur absent de `humans`) | configurer une vraie politique, ou déclarer `humans: {default: {type: approve_all}}`, ou `--allow-approve-all` |
| `run` : l'`id` d'une ligne `.jsonl` devient le `run_id` ; `.jsonl` inexistant → code 2 | utiliser `resume` pour un `id` déjà enregistré |
| Sorties de `calibrate` et `audit-verify` reformulées | préférer `--json` dans les scripts |
| `init DOSSIER` crée un projet ; `init` et `init FICHIER.yaml` inchangés | rien |
