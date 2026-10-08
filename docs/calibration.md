# Guide de calibration (GLiNER)

Le routeur `keyword` sert à prototyper. En production, un routeur GLiNER classe chaque
demande sans entraînement, guidé par les **descriptions** des labels ; `tau` décide ensuite
ce qui est routé automatiquement et ce qui part en repli (revue humaine). Ce guide donne la
démarche, de la rédaction des descriptions au choix de `tau`.

## 1. Écrire les descriptions des labels

La `description` est le seul texte que GLiNER lit pour comprendre un label (le nom du
label compte aussi : gardez-le court et parlant). Mesures faites avec
GLiNER2.5-multi-Decide (export ONNX, local) sur 30 demandes françaises étiquetées
(10 par label), labels `simple` / `complexe` / `humain` du workflow de référence :

| Style de description | Exactitude (30 ex.) |
|---|---|
| aucune description (nom du label seul) | 60 % |
| phrases complètes en français (« tâche simple sur un texte fourni : résumer, … ») | 53 % |
| verbes à l'infinitif (« transformer un texte : résumer, traduire, … ») | 70 % |
| descriptions en anglais sur des demandes en français | 60 % |
| courte liste de **noms**, en français (descriptions de 0.3) | 87 % |
| même style, `humain` et `complexe` précisés (descriptions de 0.4) | 93 % |

Une seconde mesure, plus large, **inverse ce classement** : sur 180 phrases françaises
d'assistant vocal (MASSIVE 1.1, 12 intentions, 15 par intention, même modèle, export ONNX
fp32), avec l'intervalle de confiance à 95 % :

| Style | Exactitude (180 ex.) |
|---|---|
| **nom du label seul**, en français (`reglage_alarme`) | **77,2 %** [70,6-82,7] |
| nom + phrase complète (« L'utilisateur veut régler une alarme… ») | 73,3 % [66,4-79,3] |
| nom + mots-clés | 67,8 % [60,6-74,2] |
| nom + exemple de phrase | 64,4 % [57,2-71,1] |
| nom + verbes | 62,2 % [55,0-69,0] |
| nom + courte liste de noms | 59,4 % [52,1-66,3] |

Les descriptions y créent des labels « attracteurs » (un label décrit avec « heure »
absorbait 76 prédictions sur 180) et quadruplent la taille du prompt.

**La meilleure formulation dépend donc des données.** Règles qui en découlent :

- **mesurez au moins trois styles** sur votre jeu étiqueté : nom seul, nom + phrase
  courte (« L'utilisateur veut… »), nom + courte liste de noms ; changez une seule chose à
  la fois et comparez sur les **mêmes** demandes ;
- avec beaucoup de labels (au-delà de ~15), commencez par les **noms seuls** : 60
  intentions décrites tombent à 36,8 %, 60 noms seuls tiennent 55,2 % ;
- des noms de labels **parlants**, dans la **langue des demandes** ;
- des catégories **disjointes** : un mot partagé par deux descriptions les rapproche ;
- un label « fourre-tout » (`humain` : sensible, hors périmètre…) reste le plus faible
  (8/10 ici, 3/5 sur un jeu de contrôle). Ne comptez pas sur lui seul : le **repli**
  (`fallback`, sous `tau`), les **détecteurs** (`pii`) et les **contraintes** (`forbid`,
  `redirect`) couvrent les cas sensibles de façon déterministe.

Ces mesures sont faites **sans few-shot** (les `examples` du point ne sont que des
contrôles, voir [Routage](routing.md#routeurs)) : avec `few_shot: true`, les deux
exemples du workflow de référence font tomber l'exactitude à 15/30.

L'échelle des probabilités change avec la formulation (probabilité médiane du meilleur
label : 0,30 avec les listes de noms, 0,86 avec les noms seuls) : un `tau` réglé pour une
formulation ne vaut rien pour une autre, **recalibrez** après chaque changement.
Renseignez aussi `instruction` (voir [Ce que voit le modèle](routing.md#ce-que-voit-le-modèle)).

Essayez une description sur quelques phrases avec
`petri-decide try workflow.yaml "votre demande"`, qui affiche les probabilités.

## 2. Constituer les jeux étiquetés

Deux fichiers `.jsonl` **disjoints**, une ligne `{"text": ..., "label": ...}` par demande :

- `labeled.jsonl` pour choisir `tau` (au moins 30 exemples **routés** ; 100 ou plus
  pour une estimation stable) ;
- `labeled_eval.jsonl` pour contrôler le résultat, jamais utilisé pour régler.

Prenez des demandes réelles (anonymisées), dans les proportions de la production, y
compris des cas limites. `petri-decide init projet/ --template gliner` en crée un modèle.

## 3. Choisir `tau`

```bash
petri-decide calibrate workflow.yaml labeled.jsonl --target-accuracy 0.9
```

La commande balaie `tau` et recommande le seuil qui route le plus de demandes en gardant
l'exactitude visée sur la part routée. Résultat réel (même modèle, descriptions de 0.4) :

```text
  tau   routage auto  exactitude auto  repli
  0.35   100.0%         93.3%          0.0%  ← recommandé
  0.40    86.7%         92.3%         13.3%
  0.50    60.0%         94.4%         40.0%
  0.60    23.3%        100.0%         76.7%
tau recommandé : 0.35 (routage auto 100.0%, exactitude 93.3% ≥ 90%)
```

À retenir :

- la probabilité du meilleur label est une **softmax** sur les labels du point : avec 3
  labels, elle vaut toujours au moins 1/3 et dépasse rarement 0.6. Le `tau: 0.6` du
  workflow de référence (pensé pour `keyword`) enverrait ici 77 % des demandes en repli ;
- `tau` ne corrige pas une confusion : il échange de la couverture contre de
  l'exactitude. Si l'exactitude plafonne, retravaillez les descriptions ou les labels.

### Ce que mesure la calibration : le routeur seul

`calibrate` (balayage de `tau` comme `--conformal`, et `--eval`) mesure les
probabilités **brutes du routeur** : les détecteurs (`pii`…) ne sont pas exécutés et les
contraintes (`forbid`, `redirect`) ne sont pas appliquées. C'est le sens statistique
correct : la garantie conforme dit « le label vrai est dans l'ensemble prédit avec une
probabilité ≥ 1 − α », elle porte sur le routeur. Les contraintes sont une règle
déterministe appliquée **ensuite**, à chaque décision en production : un texte signalé
dont la route est interdite part au repli (raison `all_forbidden` si toutes ses routes
le sont) ou au `redirect`, quel que soit le seuil.

En 0.4.0, la calibration appliquait les contraintes : le label vrai d'un exemple signalé
recevait une probabilité nulle (score de non-conformité 1). Dès que plus d'`alpha` des
exemples étaient signalés, le seuil devenait nul (`qhat = 1`, tous les labels
sous-calibrés, tout au repli) ; le balayage de `tau` comptait ces exemples comme des
replis ou des erreurs. Gardez donc dans vos jeux étiquetés les demandes qui contiennent
des données personnelles, avec leur vraie intention : elles comptent pour le routeur.
**Recalibrez** toute calibration produite par 0.4.0 sur un point qui a des contraintes
(voir [Migration](migration-0.4.md#de-040-à-041)).

### Optional: per-label bias and temperature (0.5.0)

A zero-shot router often prefers some labels whatever the text (a generic name, a long
description), and its softmax is rarely calibrated. Two opt-in point keys correct the
router probabilities **before** detectors, constraints, the conformal set and `tau`:

```bash
# 1. bias: fitted on UNLABELED texts that look like production traffic
petri-decide fit-bias workflow.yaml traffic.jsonl --out label_bias.json
# 2. temperature: fitted on a labeled set (negative log-likelihood, grid 0.10 to 3.00)
petri-decide calibrate workflow.yaml labeled.jsonl --fit-temperature
```

```yaml
routing:
  name: tri
  bias: label_bias.json     # or inline: {simple: 0.4, complexe: -0.1, humain: -0.3}
  temperature: 0.55         # < 1 sharpens, > 1 flattens; 1 = unchanged (default)
```

- `bias` subtracts one offset per label in log space. `fit-bias` sets it to the mean of
  `log p` of each label over the texts, centered; for a softmax router this is the same
  as centering each label's logit on its mean. No label is needed (a `label` field in the
  file is ignored); malformed inputs are skipped;
- `temperature` divides the log-probabilities: `softmax(z / T)` for a softmax router. It
  never changes the best label, only how confident the gate thinks it is;
- for any router the total mass is kept (the "sum ≤ 1" contract still holds) and a label
  at 0 stays at 0. Without these keys the router output is used unchanged;
- **recalibrate afterwards** (`tau` sweep or `--conformal`): both change the
  probabilities the thresholds were computed on. `calibrate` and `fit-bias` measure the
  router through the point's adjustments: `calibrate` uses the configured `bias` and
  `temperature`; `fit-bias` and `--fit-temperature` start from the raw router output (the
  temperature fit keeps the configured `bias`).

What to expect, measured offline on the cached GLiNER2 scores of the internal study
(French MASSIVE sample, 12 intents, 180 sentences, 2 folds: fitted on one half,
measured on the other; the replay through `fit_label_bias` gives the same counts as the
study for all 19 configurations):

| Label wording | Raw accuracy | With `bias` |
|---|---|---|
| French name + description (list of nouns) | 107/180 (59.4 %) | 136/180 (75.6 %) |
| neutral name (`option_1`...) + same description | 85/180 (47.2 %) | 124/180 (68.9 %) |
| English intent identifier, no description | 120/180 (66.7 %) | 124/180 (68.9 %) |
| French name, no description | 139/180 (77.2 %) | 135/180 (75.0 %) |

The correction helps most when the labels are poorly worded and can cost a little when
they are already good: compare on your own separate labeled set before adopting it. On
the same data, the fitted temperature was below 1 (0.45 to 0.95 depending on the label
wording), i.e. the raw softmax was under-confident.

## 4. Contrôler sur le jeu séparé

```bash
petri-decide calibrate workflow.yaml labeled_eval.jsonl
```

Sur notre jeu de contrôle de 15 demandes, `tau: 0.35` donne **80 %** d'exactitude (et non
93 %) : avec si peu d'exemples, l'estimation du jeu de réglage est optimiste. Si le
contrôle reste sous la cible, ajoutez des exemples, revoyez les descriptions, ou montez
`tau` en acceptant plus de repli. Pour une **garantie** statistique plutôt qu'une
estimation, utilisez la calibration conforme (`--conformal --alpha 0.05`, voir
[Routage](routing.md#prédiction-conforme-recommandé-en-production)) ; avec moins de ~30
exemples par label, en `--mode global` (le mode `mondrian` par défaut envoie alors
presque tout au repli).

## 5. Recalibrer

À chaque changement de modèle, de descriptions, de labels, d'instruction ou de type de
demandes. Ne passez pas à l'INT8 pour gagner du temps : avec l'export multilingue,
recalibrer ne suffit pas (voir [INT8](routing.md#int8--à-éviter-avec-lexport-multilingue)). L'empreinte de la calibration conforme entre dans l'empreinte de
configuration : un checkpoint créé avec une autre calibration n'est pas repris par défaut.
`petri-decide doctor workflow.yaml --load-models` vérifie que le modèle se charge et que
les exemples de contrôle (`examples:`) passent toujours.
