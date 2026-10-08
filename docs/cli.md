# Ligne de commande

| Commande | Rôle |
|---|---|
| `petri-decide init [FICHIER] [--force]` | écrit le workflow de référence |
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
