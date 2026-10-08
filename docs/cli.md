# Ligne de commande

| Commande | Rôle |
|---|---|
| `petri-decide init [FICHIER] [--force]` | écrit le workflow de référence |
| `petri-decide doctor [CONFIG] [--json] [--load-models]` | diagnostic sans réseau : Python, extras, variables de clés déclarées par le workflow (présentes ou non, jamais leur valeur), clé d'audit, chargement et preuve du workflow, accès aux modèles GLiNER ; code 1 si une erreur |
| `petri-decide verify CONFIG [--no-smoke] [--json]` | preuve formelle + exemples de contrôle |
| `petri-decide try CONFIG TEXTE [--point P]` | décision de routage, sans exécution |
| `petri-decide run CONFIG ENTRÉE [--out F] [--concurrency N] [--audit F] [--checkpoints D] [--retention 30d] [--allow-approve-all]` | exécute un texte ou un fichier `.jsonl` ; `--retention` purge automatiquement les checkpoints des runs terminés plus vieux que la durée ; un relecteur sans politique dans `humans` (approbation automatique implicite) est refusé sauf `--allow-approve-all` (même règle pour `resume`) ; un `approve_all` déclaré dans la configuration donne un avertissement sur stderr |
| `petri-decide resume CONFIG RUN_ID --checkpoints D [--audit F] [--force]` | reprend un run interrompu |
| `petri-decide calibrate CONFIG ÉTIQUETÉS [--point P] [--target-accuracy 0.9] [--conformal --alpha A --mode M --out F --eval F] [--json]` | balayage de `tau` (avec `--target-accuracy` : `tau` recommandé) ou calibration conforme |
| `petri-decide audit-verify FICHIER [--key-env VAR] [--allow-incomplete] [--json]` | vérifie la chaîne d'un fichier d'audit (voir [Gouvernance](governance.md)) |
| `petri-decide purge DOSSIER --older-than 30d [--all] [--json]` | supprime les checkpoints des runs **terminés** plus vieux que la durée (`30d`, `12h`, `45m`, `3600s`, `0` : tous) ; `--all` inclut les runs interrompus (plus de reprise possible) ; un run en cours n'est jamais touché |

## Formats

- Entrée de `run` : un texte, ou un fichier `.jsonl` de lignes `{"text": ..., "data": {...}, "id": ...}`.
  Une entrée qui se termine par `.jsonl` doit être un fichier existant (sinon code 2,
  « fichier introuvable »). L'`id` d'une ligne (texte ou entier, 1 à 128 caractères parmi
  lettres, chiffres, `_`, `-`, `.`) devient le `run_id` : `petri-decide resume CONFIG id`
  reprend cette ligne, et relancer le même fichier avec `--checkpoints` refuse les runs
  déjà présents au lieu de les rejouer. Deux lignes de même `id` : code 2. Sans `id`, un
  `run_id` aléatoire est attribué (colonne `id` = numéro de ligne).
- Sortie de `run` : `.csv` (une ligne par run) ou `.jsonl` (résultat complet), sinon la
  sortie standard.
- Exemples étiquetés : `.jsonl` de lignes `{"text": ..., "label": ...}`.

## Codes de sortie

| Code | Signification |
|---|---|
| 0 | succès |
| 1 | vérification en échec, au moins un run en erreur, ou audit altéré (`audit-verify`) |
| 2 | erreur d'utilisation ou de configuration |

`run` et `resume` signent l'audit avec la clé de la variable `PETRI_AUDIT_KEY` si elle
est définie (HMAC-SHA256) ; sinon l'audit est chaîné en SHA-256 simple.

La commande `run` n'exécute qu'avec les exécutants de la configuration ; pour des
exécutants Python, utilisez `type: python` ou l'API.

## `doctor`

```console
$ petri-decide doctor workflow.yaml
petri-decide 0.4.0 — diagnostic
✓ python : Python 3.12.14 (≥ 3.11 requis)
✓ pyyaml : installé (dépendance du cœur : workflows YAML)
· extra gliner : absent, utile pour : routeur type: gliner (pip install "petri-decide[gliner]")
✓ workflow : workflow.yaml chargé
✗ exécutant llm : variable SCW_SECRET_KEY absente ou vide : définissez-la (voir .env.example) avant run ; aucune requête ne partira sans elle
✓ vérification : preuve formelle réussie
⚠ clé d'audit : PETRI_AUDIT_KEY non définie : l'audit est chaîné (SHA-256) mais non signé ; ...
bilan : 1 erreur(s), 1 avertissement(s) — à corriger
```

Statuts : `✓` ok, `·` information, `⚠` avertissement, `✗` erreur (code de sortie 1).
`doctor` n'envoie **aucune** requête : il ne vérifie pas qu'une clé est valide, seulement
qu'elle est présente. Pour un modèle GLiNER Hugging Face, il regarde le cache local ;
`--load-models` charge réellement les modèles (téléchargement éventuel) puis exécute les
exemples de contrôle. `--json` donne `{"version", "config", "ok", "errors", "warnings",
"checks": [{"name", "status", "message"}]}`. En Python : `petri_decide.doctor.diagnose()`.

