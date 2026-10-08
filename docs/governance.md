# Gouvernance et traçabilité

## Audit sans données brutes

Chaque run produit une suite d'événements : `run_started`, `decision`,
`execution_started`, `fired`, `execution_failed`, `human_review`, `hook_failed`,
`run_resumed`, `run_finished`. Un événement ne contient **jamais** le texte d'une demande ni la sortie d'un modèle : seulement des noms,
des scores, des raisons et des empreintes (SHA-256, ou HMAC-SHA256 avec une clé d'audit).

| Champ | Contenu |
|---|---|
| `input_hash` | empreinte de la demande d'origine, répétée dans **chaque** événement |
| `content_hash` | empreinte de ce qu'un point de décision a routé (peut différer après un fan-in) |
| `output_hash` | empreinte **déterministe** de la sortie d'un exécutant (JSON canonique : ensembles triés, modèles Pydantic et dataclasses par leurs champs) ; une sortie sans forme canonique (objet quelconque) n'a pas d'empreinte : `output_hash` vide et `extra.output_unhashable` = son type |
| `error_type`, `error_hash` | type de l'erreur et empreinte de son message (jamais le message) |
| `config_hash` | empreinte de la configuration (calibrations comprises) |

Avec une clé d'audit (voir ci-dessous), ces empreintes de contenu sont des HMAC-SHA256
(préfixe `hmac-sha256:`) : on ne peut plus retrouver une demande courte (« Bonjour »,
un numéro de dossier) en essayant un dictionnaire de textes. Sans clé, ce sont des
SHA-256 (préfixe `sha256:`), comme en 0.3.0.

## Audit chaîné et vérification

Les événements de **chaque run** forment une chaîne, toujours active, sans
configuration :

| Champ | Contenu |
|---|---|
| `seq` | numéro de l'événement dans le run : 1, 2, 3… (un saut n'est possible que juste avant `run_resumed`) |
| `prev_hash` | `hash` de l'événement précédent du même run (absent pour le premier) |
| `hash` | empreinte de l'événement : SHA-256 (sans clé) ou HMAC-SHA256 (avec clé) de sa représentation JSON canonique (`json.dumps(..., sort_keys=True, separators=(",", ":"), ensure_ascii=False)`), champ `hash` exclu |

Vérification :

```bash
petri-decide audit-verify audit.jsonl          # code 0 : intègre, 1 : altéré
```

```python
from petri_decide import verify_audit

report = verify_audit("audit.jsonl")  # ou une liste d'événements / de dict
print(report.summary())  # report.ok, .errors, .warnings, .runs
```

La première ligne du résumé distingue le **fichier** de la **vérification** :

| Résumé | Signification |
|---|---|
| `INTÈGRE … fichier signé HMAC-SHA256, vérifié avec clé` | authentifié |
| `INTÈGRE … fichier chaîné SHA-256 sans signature, vérifié sans clé` | intègre, non authentifié (avertissement) |
| `NON AUTHENTIFIÉ (clé absente) … signatures NON vérifiées` | fichier signé, aucune clé fournie : définissez `PETRI_AUDIT_KEY` (ou `--key-env`) ; code 1 |
| `ALTÉRÉ OU INVALIDE …` | au moins une erreur d'intégrité (détail en `✗`) ; code 1 |

`report.file_mode` (`"hmac-sha256"`, `"sha256"`, `"mixte"`, `"inconnu"`) décrit le
fichier, `report.keyed` dit si une clé a servi à vérifier, `report.key_missing` signale
un fichier signé vérifié sans clé.

La vérification signale la **suppression**, la **modification**, la **duplication** ou
le **réordonnancement** d'un événement, une ligne coupée, et un run **tronqué** (dernier
événement autre que `run_finished` ; `--allow-incomplete` / `allow_incomplete=True` pour
un run en cours ou interrompu). Les runs peuvent être entrelacés dans le fichier
(`run_many`). Pour un audit SQL, passez les `payload` triés par `run_id, seq` :
`verify_audit(json.loads(p) for (p,) in conn.execute("SELECT payload FROM petri_decide_audit ORDER BY run_id, seq"))`.

**Reprise.** Après un crash, `run_resumed` se rattache (`prev_hash`) au dernier
événement couvert par le checkpoint. Les événements du pas interrompu (émis après ce
checkpoint, puis rejoués) restent dans le fichier ; la vérification les compte et le
signale en avertissement.

### Clé d'audit (recommandée en production)

Définissez la variable d'environnement `PETRI_AUDIT_KEY` (au moins 16 caractères
aléatoires, par exemple `python -c "import secrets; print(secrets.token_urlsafe(32))"`),
dans le processus qui exécute **et** dans celui qui vérifie. Rien d'autre à changer :
`Orchestrator`, `run`, `resume` et `audit-verify` la lisent automatiquement. En Python,
`Orchestrator(..., audit_key=...)` ou `audit_key_env="AUTRE_VARIABLE"` (`None` : jamais
de clé) ; en ligne de commande, `audit-verify --key-env AUTRE_VARIABLE`.

- La clé n'est jamais écrite (audit, checkpoint, provenance, messages) ; seules des
  sous-clés dérivées servent aux calculs. `provenance["audit_chain"]` indique seulement
  l'algorithme (`hmac-sha256` ou `sha256`).
- Un run doit être repris avec la **même** clé : sinon `resume` refuse avec un message
  explicite (la chaîne deviendrait invérifiable).
- Avec une clé, un événement non signé (`sha256:`) est une erreur : on ne peut pas
  « rétrograder » le fichier en le recalculant sans clé.

### Limites

- **Sans clé**, le chaînage détecte les accidents et les retouches partielles, mais
  **pas** une personne capable de réécrire tout le fichier : elle peut recalculer toute
  la chaîne. `audit-verify` le rappelle par un avertissement. Utilisez une clé (gardée
  hors de portée de ceux qui peuvent écrire l'audit) pour une preuve d'intégrité.
- Le chaînage est **par run** : supprimer un run entier du fichier n'est pas détectable
  par le fichier seul. Comparez la liste des runs (`report.runs`) à votre source de
  vérité (base métier, journal des demandes) si nécessaire.
- La fin d'un pas interrompu par un crash (événements émis après le dernier checkpoint)
  n'est pas vérifiable : ces événements ne font pas partie du chemin finalement suivi.
- Un fichier d'audit écrit par 0.3.0 (sans `hash`) est signalé « non chaîné ».

## Destinations

<!-- doc-test: fragment (variables du contexte : cfg, psycopg, dsn) -->
```python
from petri_decide import DbApiAuditSink, JsonlAuditSink, Orchestrator, OtelObserver

Orchestrator(
    cfg,
    audit=[
        JsonlAuditSink("audit.jsonl"),
        DbApiAuditSink(lambda: psycopg.connect(dsn), paramstyle="format"),
        OtelObserver(),  # un span par événement
    ],
)
```

L'audit est **fail-closed** : si une destination échoue, le run s'arrête. Aucun
traitement n'a lieu sans trace : avant d'appeler un exécutant ou un relecteur,
l'orchestrateur émet `execution_started` (transition, `extra.kind`, `extra.budget` pour un
exécutant ou `extra.reviewer` pour une revue) ; si cet événement ne peut pas être écrit,
l'exécutant n'est **pas** appelé. Un `execution_started` sans `fired` /
`execution_failed` correspondant signale une exécution interrompue (arrêt brutal, audit
devenu indisponible) : son effet de bord a pu avoir lieu. Un exécutant non appelé faute
de budget n'a pas d'`execution_started` (seulement `execution_failed`).

`JsonlAuditSink` est **durable par défaut** : chaque `emit` attend que la ligne soit sur
le disque (`os.fsync`, et le dossier à la création du fichier). Pour un gros volume où
la perte des dernières lignes en cas de coupure de courant est acceptable,
`JsonlAuditSink("audit.jsonl", fsync=False)` se contente de `flush` (la ligne survit à
un arrêt du processus, pas à une panne du système).

`DbApiAuditSink` peut être partagé par plusieurs runs en parallèle (`run_many`, fan-out) :
toutes les écritures passent par un thread d'écriture dédié qui possède l'unique
connexion. Une fabrique simple comme `lambda: sqlite3.connect("audit.db")` suffit (pas
besoin de `check_same_thread=False`). `emit` reste synchrone et relève l'erreur du pilote
dans le run concerné ; une connexion devenue inutilisable est rouverte au prochain
événement. `close()` peut être appelé depuis n'importe quel thread.

## Provenance

`result.provenance` décrit ce qui a produit le résultat : version, empreinte de
configuration, preuve faite ou non, routeur de chaque point (type, modèle), empreinte de
chaque calibration conforme, et chaque exécutant (type, modèle, URL ; jamais de secret).

## Revues humaines

Chaque paire `approve`/`reject` désigne un `reviewer`. Un relecteur nommé sans politique
est refusé au démarrage. Branchez votre outil de validation avec une politique Python :

<!-- doc-test: fragment (variables du contexte : cfg et vos deux politiques de revue) -->
```python
from petri_decide import Orchestrator

Orchestrator(cfg, human={"expert": file_validation_experts, "manager": file_validation_managers})
```

## Pour un comité de risque

Les éléments à présenter : le rapport `verify` (propriétés prouvées et bornes),
la calibration conforme et son évaluation sur un jeu séparé (taux de couverture et de
repli humain), un extrait d'audit et la provenance d'un résultat. Ces éléments aident à
documenter un système ; ils ne remplacent pas une analyse juridique de conformité.
