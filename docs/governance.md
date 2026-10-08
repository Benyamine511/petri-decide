# Gouvernance et traçabilité

## Audit sans données brutes

Chaque run produit une suite d'événements : `run_started`, `decision`, `fired`,
`execution_failed`, `human_review`, `run_resumed`, `run_finished`. Un événement ne
contient **jamais** le texte d'une demande ni la sortie d'un modèle : seulement des noms,
des scores, des raisons et des empreintes SHA-256.

| Champ | Contenu |
|---|---|
| `input_hash` | empreinte de la demande d'origine, répétée dans **chaque** événement |
| `content_hash` | empreinte de ce qu'un point de décision a routé (peut différer après un fan-in) |
| `output_hash` | empreinte de la sortie d'un exécutant |
| `error_type`, `error_hash` | type de l'erreur et empreinte de son message (jamais le message) |
| `config_hash` | empreinte de la configuration (calibrations comprises) |

## Destinations

```python
from petri_decide import JsonlAuditSink, DbApiAuditSink, OtelObserver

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
traitement n'a lieu sans trace.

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

```python
Orchestrator(cfg, human={"expert": file_validation_experts, "manager": file_validation_managers})
```

## Pour un comité de risque

Les éléments à présenter : le rapport `verify` (propriétés prouvées et bornes),
la calibration conforme et son évaluation sur un jeu séparé (taux de couverture et de
repli humain), un extrait d'audit et la provenance d'un résultat. Ces éléments aident à
documenter un système ; ils ne remplacent pas une analyse juridique de conformité.
