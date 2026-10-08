# Ligne de commande

| Commande | Rôle |
|---|---|
| `petri-decide init [FICHIER] [--force]` | écrit le workflow de référence |
| `petri-decide verify CONFIG [--no-smoke] [--json]` | preuve formelle + exemples de contrôle |
| `petri-decide try CONFIG TEXTE [--point P]` | décision de routage, sans exécution |
| `petri-decide run CONFIG ENTRÉE [--out F] [--concurrency N] [--audit F] [--checkpoints D]` | exécute un texte ou un fichier `.jsonl` |
| `petri-decide resume CONFIG RUN_ID --checkpoints D [--audit F] [--force]` | reprend un run interrompu |
| `petri-decide calibrate CONFIG ÉTIQUETÉS [--point P] [--conformal --alpha A --mode M --out F --eval F]` | balayage de `tau` ou calibration conforme |
| `petri-decide audit-verify FICHIER [--key-env VAR] [--allow-incomplete] [--json]` | vérifie la chaîne d'un fichier d'audit (voir [Gouvernance](governance.md)) |

## Formats

- Entrée de `run` : un texte, ou un fichier `.jsonl` de lignes `{"text": ..., "data": {...}, "id": ...}`.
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
