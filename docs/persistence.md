# Persistance et reprise

Le marquage du réseau, plus les données de la tâche, constitue l'état **complet** d'un
run. Avec un stockage de checkpoints, il est sauvegardé après chaque pas (écriture
atomique : jamais de fichier à moitié écrit).

```python
from petri_decide import FileCheckpointStore, Orchestrator

orch = Orchestrator("workflow.yaml", checkpoints=FileCheckpointStore("checkpoints/"))
orch.run(texte, run_id="dossier-42")
# ... crash, redémarrage ...
orch.resume("dossier-42")
```

En ligne de commande : `petri-decide run ... --checkpoints DOSSIER`, puis
`petri-decide resume workflow.yaml RUN_ID --checkpoints DOSSIER`.

## Sémantique

- **Au moins une fois** : le pas en cours au moment du crash est rejoué. Un exécutant à
  effet de bord externe (paiement, envoi) doit être idempotent, par exemple en utilisant
  `task.run_id` comme clé d'idempotence.
- Un run terminé n'est jamais rejoué : `resume` renvoie son résultat.
- Si la configuration (ou une calibration) a changé depuis le checkpoint, `resume`
  refuse ; `force=True` (`--force`) passe outre en connaissance de cause.
- **Numéros d'audit (`seq`) uniques et croissants par run**, même après une reprise.
  Chaque checkpoint réserve un bloc de numéros (`seq_reserved`) avant que les événements
  correspondants soient émis ; une reprise repart au-delà de cette réserve. Les
  événements émis après le dernier checkpoint (pas interrompu, rejoué à la reprise)
  restent donc dans l'audit, et la reprise ne réutilise jamais leur `seq` : il peut y
  avoir un **saut de numéros** juste avant `run_resumed`, jamais de doublon. Le tout
  premier checkpoint est écrit avant `run_started` : si cette sauvegarde échoue, rien
  n'est émis et le même `run_id` peut être relancé.
- Les sorties doivent être sérialisables en JSON ou être des `BaseModel` Pydantic
  (restaurés à l'identique si leur classe est importable). Sinon, l'erreur arrive **à la
  sauvegarde**, pas à la reprise.

## Stockage maison

Tout objet qui implémente `save`, `load`, `delete` et `list_runs`
(`petri_decide.persistence.CheckpointStore`) convient : Redis, base SQL, stockage objet.
