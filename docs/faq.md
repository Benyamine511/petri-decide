# FAQ et dépannage

Premier réflexe : `petri-decide doctor workflow.yaml` (aucune requête envoyée). Il
signale extras manquants, variables de clés absentes, workflow invalide ou non prouvé,
modèle GLiNER introuvable, clé d'audit trop courte.

## Installation et configuration

**`les fichiers YAML nécessitent PyYAML`**
PyYAML fait partie des dépendances depuis 0.4 ; l'environnement a été installé sans les
dépendances (`pip install --no-deps`) : `pip install pyyaml`.

**`routeur gliner : module 'gliner2' introuvable ; installez l'extra …`**
`pip install "petri-decide[gliner]"` (PyTorch, lourd) ou, sans PyTorch, un export ONNX
avec `pip install "petri-decide[onnx]"` et `router: {type: gliner-onnx, export_dir: …}`.

**`export GLiNER ONNX incomplet dans … : model.onnx introuvable(s)`**
`export_dir` est relatif au fichier de configuration ; vérifiez-le, ainsi que
`model_file` (par exemple `model_int8.onnx`).

**`routing.tri.detectors : détecteur(s) inconnu(s) ['pii_gliner']`**
Le seul détecteur intégré est `pii`. Un détecteur maison passé en Python
(`Orchestrator(detectors=…)`) n'existe pas pour la CLI : déclarez-le dans la clé racine
`detectors` (`pii_gliner: {class: "mon_module:MonDetecteur", options: {…}}`), voir
[Détecteurs maison](routing.md#détecteurs-maison).

**`clé en double 'finish' (ligne 7, colonne 5 ; première occurrence ligne 6)`**
Deux entrées portent le même nom dans un même bloc : renommez ou supprimez l'une.

**`… désignent le même réglage : n'en donnez qu'un`**
Un réglage et son ancien alias sont donnés ensemble (`instructions` et `system`,
`output_type` et `output_model`, `settings` et `extra_body`) : gardez le nouveau nom.

**`Vérification : ÉCHEC` au démarrage (`VerificationError`)**
Le réseau peut se bloquer, boucler ou dépasser un budget. `petri-decide verify
workflow.yaml` affiche chaque violation avec son **chemin témoin** (la suite de
transitions qui y mène). Voir [Vérification](verification.md).

**`store_conflict : A et B écrivent la même clé store …`**
Deux exécutants exécutés dans le même lot parallèle écriraient la même clé : utilisez
des clés `store` distinctes ou `net.parallel: false`.

## Exécutants et LLM

**`variable d'environnement SCW_SECRET_KEY absente ou vide … (aucune requête envoyée)`**
Définissez la variable dans l'environnement du processus (`export`, `$env:` sous
PowerShell, gestionnaire de secrets). Un fichier `.env` n'est pas lu automatiquement :
chargez-le (`set -a; . ./.env; set +a`). Un serveur local sans clé (Ollama) se déclare
sans `api_key_env`.

**`HTTP 401 … clé d'API refusée` / `HTTP 403 … clé invalide … ou sans droits`**
Clé fausse, expirée ou d'un autre fournisseur (Scaleway répond 403 à une clé
invalide). Vérifiez aussi que `base_url` correspond au fournisseur de la clé.

**`HTTP 404 … modèle … ou adresse introuvable`**
Nom de modèle inexact ou `base_url` sans `/v1`.

**`HTTP 429 …`** : quota ou débit dépassé ; réduisez `--concurrency`, espacez les runs,
ou augmentez le quota. **`HTTP 5xx …`** : incident chez le fournisseur ; le réseau
traite l'échec (`on_failure`, reprise budgétée).

**`délai total dépassé (60 s) en attendant …`**
Le modèle a mis plus que `timeout` (délai total de l'appel). Augmentez `timeout` dans
l'exécutant, ou `timeout: null` pour aucun délai (déconseillé en production).

**`limite de requêtes atteinte` / `BudgetExceeded`**
L'exécutant a dépassé son `max_calls` (ou le budget `net.max_calls` du run). Augmentez
la borne dans le workflow : `verify` reprouve alors la borne globale.

**`TypeError … lecture seule … store`** dans un exécutant
`task.data` et les sorties sont en lecture seule : copiez avant de modifier
(`dict(task.data)`), ou écrivez un résultat partagé via `store`.

## Exécution, reprise, audit

**Toutes mes demandes partent en revue humaine**
La confiance du routeur reste sous `tau`. Avec GLiNER, la probabilité du meilleur label
dépasse rarement 0.6 : `petri-decide calibrate workflow.yaml labeled.jsonl
--target-accuracy 0.9` recommande un seuil. Voir [Calibration](calibration.md).

**`relecteur(s) default sans politique dans humans : les revues seraient approuvées
automatiquement`** (code 2)
`petri-decide run` refuse d'approuver en silence. Configurez `humans.default`
(`interactive`, `reject_if_matches`…), ou pour un essai `--allow-approve-all`.

**`run 'r1' déjà en cours d'exécution (processus 4242 sur l'hôte …)`**
Un autre processus exécute ce `run_id`. Attendez sa fin ; s'il a été tué, le verrou a
été rendu par le système : relancez avec `resume`.

**`la configuration a changé depuis ce checkpoint (force=True pour passer outre)`**
Le workflow (ou sa calibration) a été modifié depuis le début du run. Reprenez avec
l'ancienne configuration, ou `resume(run_id, force=True)` / `petri-decide resume … --force`
si le changement est sans effet sur ce run.

**`… passez-la à Orchestrator(checkpoint_models=[...])`** à la reprise
Le checkpoint contient un modèle Pydantic qu'aucun exécutant ne déclare (ni
`output_type`, ni annotation de retour) : ajoutez la classe à `checkpoint_models`.

**`clé d'audit trop courte (PETRI_AUDIT_KEY)`**
Au moins 16 caractères aléatoires :
`python -c "import secrets; print(secrets.token_urlsafe(32))"`.

**`audit-verify` : `NON AUTHENTIFIÉ (clé absente)`**
Le fichier est signé : définissez `PETRI_AUDIT_KEY` (ou `--key-env AUTRE_VARIABLE`).

## Windows

**Caractères `\u2713` dans une sortie redirigée**
La console redirigée n'est pas en UTF-8 : petri-decide échappe les caractères non
représentables au lieu de planter. Pour des symboles lisibles : `set PYTHONUTF8=1`
(ou `$env:PYTHONUTF8 = "1"`).

**Fichiers `.lock` dans le dossier de checkpoints**
Présents pendant un run ; supprimés à la fin (y compris sous Windows depuis 0.4). Un
`.lock` laissé par un processus tué ne bloque pas la reprise.
