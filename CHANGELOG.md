# Journal des modifications

## 0.3.0

Reconstruction complète du framework à partir de la conception 0.2, organisée par
périmètre (`net`, `verify`, `routing`, `execution`, `human`, `audit`, `persistence`,
`config`). Le format de configuration 0.2 est conservé ; vérifiez vos fichiers avec
`petri-decide verify` (les clés inconnues sont désormais refusées).

### Ajouts

- **Borne prouvée sur les appels de modèle** : `max_calls` par transition et par réseau.
  Les exécutants fournis l'appliquent (Pydantic AI : `UsageLimits(request_limit=…)`),
  les exécutants maison via `task.charge()`. La preuve couvre ainsi les boucles internes
  des agents, plus seulement la boucle externe.
- **Prédiction conforme** (`conformal`, `petri-decide calibrate --conformal`) : garantie
  de couverture statistique en remplacement de `tau`, globale ou par label (Mondrian).
- **Issues métier typées** (`outcomes` + `Outcome`) : une décision métier n'est plus
  déguisée en échec technique.
- **Fan-out parallèle** : les exécutants indépendants d'un même pas tournent en parallèle
  (`net.parallel`, activé par défaut), avec un résultat déterministe.
- **Checkpoints et reprise après crash** (`FileCheckpointStore`, `resume`), avec contrôle
  de l'empreinte de configuration.
- **Un relecteur par revue humaine** (`reviewer`, `humans`), sans approbation silencieuse
  pour un relecteur nommé sans politique.
- **Secrets** : clés jamais tracées, relues à chaque appel ; compatible avec un
  *credential broker* (aucune clé dans le processus).
- `store` : la sortie d'un exécutant est écrite dans `task.data`, lisible par un second
  point de décision (`field`).
- Audit : `input_hash` de la demande d'origine dans **chaque** événement, `content_hash`
  de ce que chaque point a routé ; destinations JSONL, SQL (DB-API) et OpenTelemetry.
- Commandes `resume` et `calibrate --conformal --eval`.

### Changements

- Les exécutants reçoivent une **vue en lecture seule** (`TaskView`). Un exécutant qui
  modifiait la tâche doit renvoyer sa sortie et déclarer `store`.
- Un exécutant qui échoue sans `on_failure` lève `RunError` ; `verify` le signale.
- L'audit est *fail-closed* : une destination en erreur interrompt le run.
