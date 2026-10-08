# Persistance et reprise

Le marquage du réseau, plus les données de la tâche, constitue l'état **complet** d'un
run. Avec un stockage de checkpoints, il est sauvegardé après chaque pas (écriture
atomique : jamais de fichier à moitié écrit ; `FileCheckpointStore` synchronise le
fichier puis le dossier, donc un checkpoint écrit survit à une coupure de courant).

```python
from petri_decide import FileCheckpointStore, Orchestrator

orch = Orchestrator("workflow.yaml", checkpoints=FileCheckpointStore("checkpoints/"))
orch.run("Compare les offres A et B", run_id="dossier-42")
# ... crash, redémarrage : reprise au dernier checkpoint (résultat rendu si le run est fini)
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
- Les sorties et `data` doivent être des valeurs JSON, des `tuple`, `set`/`frozenset`,
  des dictionnaires (clés quelconques : `{1: "a"}` revient `{1: "a"}`) ou des
  `BaseModel` Pydantic. Le codage est **réversible** : la reprise retrouve exactement
  les mêmes types. Sinon, l'erreur arrive **à la sauvegarde**, pas à la reprise.
- **Un checkpoint n'importe jamais de code.** Un modèle Pydantic n'est restauré que si
  sa classe est autorisée : sont enregistrées **d'office** les classes `output_type` /
  `output_model` des exécutants, celles de l'annotation de retour de vos fonctions
  (`def analyser(t) -> Analyse`, `-> Analyse | None`, `-> list[Analyse]`, y compris
  `type: python` et les objets appelables) et celles déjà sauvegardées par le même
  processus ; pour une
  autre classe (par exemple un modèle placé dans `data` par votre code), passez-la à
  `Orchestrator(..., checkpoint_models=[MaClasse])`. Sinon, `resume` lève
  `CheckpointError` avec ce conseil, au lieu d'importer le module désigné par le
  fichier. Les checkpoints 0.3.0 restent lisibles (mêmes règles pour leurs modèles).

## Une seule exécution à la fois par `run_id`

`run` et `resume` **réservent** le `run_id` avant tout traitement et le libèrent à la
fin (succès ou erreur). Un second lancement simultané du même run (autre thread,
`run_many` avec un doublon, autre processus sur le même dossier de checkpoints) échoue
aussitôt avec `RunLockedError` (sous-classe de `CheckpointError`), **sans rien
exécuter**, avec un message qui dit quoi faire (attendre, ou `resume` si l'autre
exécution a été interrompue). Rien à configurer.

- `FileCheckpointStore` : verrou de fichier du système sur `<run_id>.lock` (le fichier
  indique le processus, l'hôte et l'heure, pour le diagnostic). Le système rend le verrou
  si le processus meurt, même brutalement : un `.lock` restant après un crash ne bloque
  pas la reprise, aucune intervention manuelle n'est nécessaire. Le verrou est tenu par
  l'objet `FileCheckpointStore` : gardez-le vivant pendant le run (c'est le cas quand il
  est passé à `Orchestrator`). Sur un dossier réseau, l'exclusivité dépend du support des
  verrous par le système de fichiers (NFSv4 : oui ; certains montages SMB : non).
- `MemoryCheckpointStore`, et l'orchestrateur sans stockage : exclusivité dans le
  processus.

## Rétention : purger les checkpoints terminés

Un checkpoint contient le texte de la demande, les données et les sorties **en clair**.
Une fois le run terminé, il ne sert plus qu'à rejouer `resume` (qui renvoie le résultat
sans rien réexécuter) : supprimez-les régulièrement.

```python
from datetime import timedelta

from petri_decide import FileCheckpointStore

store = FileCheckpointStore("checkpoints/")
store.purge(timedelta(days=30))  # runs terminés, sauvegardés il y a plus de 30 jours
store.purge(0, finished_only=False)  # tout, y compris les runs interrompus
```

```bash
petri-decide purge checkpoints/ --older-than 30d   # par exemple dans un cron quotidien
```

Ou, sans cron, laissez l'orchestrateur purger lui-même (option `retention`, désactivée par
défaut) :

<!-- doc-test: fragment (variables du contexte : cfg, store) -->
```python
from petri_decide import Orchestrator

Orchestrator(cfg, checkpoints=store, retention="30d")  # ou 3600 (secondes), timedelta(...)
```

```bash
petri-decide run workflow.yaml demandes.jsonl --checkpoints checkpoints/ --retention 30d
```

Après chaque `run`/`resume` (au plus une fois par minute), les checkpoints des runs
**terminés** plus vieux que la durée sont supprimés ; un run en cours ou interrompu n'est
jamais touché. Une purge qui échoue (disque, droits) ne fait jamais échouer le run : elle
émet un `RuntimeWarning`. `retention` sans stockage capable de purger (`SupportsPurge`)
lève `ConfigError` dès la construction.

Pour ne **jamais** conserver les données brutes d'un run terminé, même avant la purge :

<!-- doc-test: fragment (variables du contexte : cfg, store) -->
```python
from petri_decide import Orchestrator

Orchestrator(cfg, checkpoints=store, keep_finished_data=False)
```

Le dernier checkpoint d'un run terminé ne garde alors que le chemin, les décisions (sans
contenu : empreintes seulement), les compteurs et l'état final (`"redacted": true`) ;
`resume` d'un tel run renvoie ce résultat, sans texte, `data`, sorties ni messages
d'erreur. Le résultat renvoyé par `run` reste complet. Un run interrompu garde tout ce
qu'il faut pour être repris.

L'âge est celui de la dernière sauvegarde. Un run en cours d'exécution (réservé) n'est
jamais supprimé. Les runs interrompus ne le sont qu'à la demande (`finished_only=False`,
`--all`) : ils ne pourraient plus être repris. Pour un stockage maison, l'interface
facultative `SupportsPurge` décrit la méthode `purge`.

## Windows

Le stockage par fichiers fonctionne sous Windows avec les mêmes garanties d'exclusivité :
le verrou passe par `msvcrt.locking` (sur un octet situé loin du contenu, pour que le
détenteur reste lisible dans le message `RunLockedError`) au lieu de `fcntl.flock`, et le
système le rend à la fermeture ou à la mort du processus. Différences :

- `fsync` d'un dossier n'existe pas sous Windows : après une coupure de courant, le
  dernier renommage peut être perdu (le fichier, lui, est synchronisé) ;
- `os.replace` y échoue si la cible est ouverte par un autre programme (antivirus,
  indexation) : l'écriture est retentée 5 fois (50 ms à 800 ms) avant l'erreur ;
- les droits `0600` des checkpoints (POSIX) n'ont pas d'équivalent : protégez le dossier
  par ses ACL ;
- `run_id` refuse partout les noms réservés par Windows (`CON`, `NUL`, `COM1`…).

## Stockage maison

Tout objet qui implémente `save`, `load`, `delete` et `list_runs`
(`petri_decide.persistence.CheckpointStore`) convient : Redis, base SQL, stockage objet.

Pour l'exclusivité entre machines, ajoutez `claim(run_id)` et `release(run_id)`
(`petri_decide.persistence.SupportsClaims`) : `claim` lève `RunLockedError` si le run est
pris, et doit reprendre une réservation dont le détenteur a disparu (par exemple un bail
Redis `SET NX PX` renouvelé, ou un verrou consultatif PostgreSQL de session). Sans ces
méthodes, l'exclusivité n'est garantie que dans le processus.
