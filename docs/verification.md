# Vérification

```bash
petri-decide verify workflow.yaml          # code 0 si tout est prouvé et contrôlé
```

## Ce qui est prouvé

L'exploration parcourt **tous** les marquages atteignables avec la même fonction de pas
que le moteur, en énumérant toutes les issues possibles : chaque label, repli et erreur
de chaque point de décision ; succès, issues typées et échec de chaque exécutant ;
approbation et rejet de chaque revue.

| Propriété | Signification |
|---|---|
| absence de blocage | tout run finit avec un seul jeton terminal et aucun jeton orphelin |
| terminaison | aucun cycle : aucun run infini |
| conservation des budgets | `pool + used` constant dans tous les états |
| `max_fires` | le plus long run possible ne dépasse pas le garde-fou |
| `max_calls` | le run le plus coûteux ne dépasse pas la borne d'appels déclarée |
| `store` sans collision | deux exécutants d'un même lot parallèle n'écrivent jamais la même clé `store` (violation `store_conflict`) ; les cas certains d'après la structure sont refusés dès le chargement (`ConfigError`) |

Chaque violation est accompagnée d'un **chemin témoin** : la suite de transitions qui y
mène depuis l'état initial.

```
✗ deadlock : run bloqué, jetons restants : {'fraud_failed': 1, 'coverage_failed': 1}
    témoin : route_complet → fraud_error → coverage_error
```

Les **avertissements** signalent ce qui n'est pas une violation mais mérite attention :
transition jamais tirable, place terminale jamais atteinte, exécutant sans `on_failure`,
point de décision sans transition `error`.

Les **exemples de contrôle** (`examples` des points de décision) vérifient que des
textes connus partent sur la route attendue avec le routeur configuré.

## Au démarrage

`Orchestrator(...)` refuse de démarrer si la preuve échoue (`VerificationError`, avec le
rapport dans `.report`). `require_verified=False` le permet, pour l'outillage seulement.

## Ce qui n'est pas prouvé

- la justesse des réponses des modèles et du routage (elle se mesure : `calibrate`) ;
- un exécutant sans `on_failure` : son échec arrête le run par une `RunError` ;
- un point de décision sans `error` : une entrée malformée arrête le run (`MalformedInput`) ;
- les arrêts hors réseau : destination d'audit ou stockage de checkpoints en échec
  (*fail-closed*), run déjà en cours (`RunLockedError`), dépassement de budget déclaré
  après coup par un exécutant (`RunError`) ;
- les appels de modèle non comptés (code maison qui n'appelle ni `task.charge()` ni
  `task.record()`) : les bornes `max_calls` ne portent que sur les appels comptés ;
- les effets de bord externes des exécutants (paiement, e-mail...) ;
- les ressources partagées **entre** runs (un budget global commun n'est pas modélisé).

L'exploration est exhaustive : au-delà de 200 000 états, elle s'arrête avec une
violation `state_limit` plutôt que de donner une fausse assurance. La limite est contrôlée
à chaque état produit, y compris pendant l'énumération des issues d'un lot : un lot de k
exécutants avec `on_failure` (2^k combinaisons) s'arrête dès la limite atteinte, sans
construire d'abord la liste complète.
