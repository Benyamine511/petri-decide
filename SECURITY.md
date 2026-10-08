# Politique de sécurité

petri-decide sert à encadrer des agents qui traitent des demandes réelles : une faille
qui contourne une garantie documentée est traitée comme une priorité.

## Signaler une vulnérabilité

**N'ouvrez pas de ticket public.** Écrivez à
**[contact à compléter par le mainteneur avant publication]** en indiquant :

- la version (`petri-decide --version`) et la sortie de `petri-decide doctor` (elle ne
  contient jamais la valeur d'une clé) ;
- une configuration minimale et les étapes qui reproduisent le problème ;
- ce que vous avez observé, ce qui était attendu, et l'impact selon vous.

N'envoyez ni clé, ni donnée personnelle réelle, ni fichier d'audit de production.

## Versions concernées

Les corrections sont faites sur la dernière version publiée (actuellement la série
0.4). Une version qui corrige une faille le signale dans le [CHANGELOG](CHANGELOG.md).

## Ce qui est une vulnérabilité

Tout contournement d'une garantie décrite dans la documentation, par exemple :

- un run qui atteint un état que `verify` a déclaré impossible, ou dépasse une borne
  prouvée (`max_fires`, `max_calls`, budgets) ([Vérification](docs/verification.md)) ;
- un label interdit par une contrainte active qui sort malgré tout de la porte de
  décision ([Routage](docs/routing.md#la-porte-de-décision)) ;
- le texte d'une demande, une sortie de modèle ou la valeur d'une clé qui apparaît dans
  l'audit, un message d'erreur, la sortie de `doctor` ou de la CLI
  ([Gouvernance](docs/governance.md)) ;
- une falsification d'un audit **signé** (`PETRI_AUDIT_KEY`) que `audit-verify` ne
  détecte pas ;
- un `run_id` ou un chemin de la configuration qui permet d'écrire hors du dossier
  prévu ([Persistance](docs/persistence.md)) ;
- un module importé alors qu'il n'est pas déclaré dans la configuration.

## Ce qui n'en est pas une (limites documentées)

- **Une configuration est du code** : `callable`, `class`, `output_type`, les hooks et
  le `gliner_onnx.py` d'un export ONNX sont exécutés au chargement. Ne chargez que des
  configurations et des exports de confiance ([Configuration](docs/configuration.md#executors)).
- Les **checkpoints** contiennent la demande, les données et les sorties **en clair** :
  protégez leur dossier et purgez-les ([Persistance](docs/persistence.md#rétention--purger-les-checkpoints-terminés)).
- Un audit **non signé** est chaîné (SHA-256) mais peut être entièrement recalculé par
  quelqu'un qui réécrit tout le fichier ([Production](docs/production.md#audit-signé)).
- Le détecteur `pii` intégré est un filet de sécurité : il ne voit ni noms ni adresses
  ([Routage](docs/routing.md#le-détecteur-pii-intégré)).
- La justesse du routage et la qualité des réponses d'un modèle se **mesurent** ; elles
  ne sont pas garanties.
