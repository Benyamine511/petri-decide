# Routage

## La porte de décision

Un routeur ne décide rien : il renvoie une probabilité par label. La porte applique
ensuite, à **tout** routeur :

1. **validation** : entrée vide, non textuelle, trop longue, caractères de contrôle →
   transition `error` (le routeur n'est même pas appelé) ;
2. **détecteurs** → drapeaux, par exemple `pii` ;
3. **contrat** du routeur : chaque label présent, probabilités finies dans [0, 1],
   somme ≤ 1, sinon `ContractViolation` ;
4. **contraintes** : la probabilité des labels interdits est retirée (ou transférée sur
   `redirect`) **avant** le choix, voir [Contraintes](#contraintes) ;
5. **sélection** parmi les labels non interdits : prédiction conforme si `conformal` est
   configuré (les labels interdits sont retirés de l'ensemble prédit), sinon `tau`
   (celui du label s'il en a un). En dessous → `fallback` ; une probabilité nulle ne
   route jamais automatiquement, même avec `tau: 0` ;
6. **garde-fou final** : une décision qui désignerait malgré tout un label interdit part
   au `fallback` (raison `…+forbidden_label`). Un label interdit ne peut donc jamais sortir.

`petri-decide try workflow.yaml "texte"` montre la décision et les probabilités.

## Contraintes

```yaml
detectors: [pii, secret]   # « secret » : détecteur maison (voir ci-dessous)
constraints:
  - {when: pii, forbid: [complexe], redirect: humain}   # pas de LLM sur des données personnelles
  - {when: secret, forbid: [simple, complexe]}           # masse retirée : repli probable
```

### Détecteurs maison

Un détecteur est une fonction `texte -> bool`. Deux façons de le brancher :

- en Python : `Orchestrator(config, detectors={"secret": f})` (prioritaire) ;
- dans la configuration (donc aussi pour la CLI : `verify`, `try`, `run`, `calibrate`,
  `doctor`), clé **racine** `detectors` :

```yaml
detectors:
  pii_gliner: {class: "mes_detecteurs:GlinerPii", options: {seuil: 0.4}}
  secret:     {callable: "mes_detecteurs:contient_un_secret"}
routing:
  detectors: [pii, pii_gliner, secret]
```

`class` est appelée une fois au chargement avec `options` (arguments nommés) et
l'instance sert de détecteur ; `callable` désigne directement la fonction. Le module est
cherché d'abord dans le dossier de la configuration (le temps de l'import seulement),
comme pour les exécutants `python` et les hooks. Garde-fous : seul le code **déclaré** est
importé ; un module de la bibliothèque standard est refusé (`os:system` recevrait le
texte de la demande) ; un détecteur déclaré mais utilisé par aucun point, ou une clé
inconnue, est refusé au chargement ; `petri-decide doctor` liste le code maison chargé.
Une configuration qui déclare du code reste du code exécuté : n'utilisez que des fichiers
de confiance.

Un **routeur** maison se déclare de la même façon dans le point de décision :
`router: {type: python, class: "mes_routeurs:MonRouteur", options: {...}}` ; l'instance
doit avoir une méthode `probabilities(text, labels, instruction)`.

### Le détecteur `pii` intégré

Il repère, par expressions régulières **et sommes de contrôle** (pour limiter les faux
positifs) :

| Donnée | Formes reconnues |
|---|---|
| e-mail | `jean@exemple.fr`, masqué : `jean (at) exemple.fr`, `jean[at]exemple[dot]fr`, `jean arobase exemple point fr` |
| téléphone | `06 12 34 56 78`, `06.12.34.56.78`, `0612345678`, `+33 (0)6…`, `0033 6…`, international `+44 20 7946 0958`, `0044 …` |
| IBAN | majuscules ou minuscules, groupé ou non, **clé mod 97 vérifiée** (longueur du pays contrôlée) |
| NIR (sécurité sociale) | 15 chiffres groupés ou non, Corse `2A`/`2B`, **clé vérifiée** |
| carte bancaire | 13 à 19 chiffres, **Luhn vérifié** (un SIRET groupé `3-3-3-5` est ignoré) |

**Limites** : il ne voit ni noms, ni adresses postales, ni dates de naissance, ni numéros
écrits en lettres (« zéro six… ») ou volontairement brouillés ; un IBAN ou un NIR à clé
fausse (faute de frappe) n'est pas repéré. C'est un filet de sécurité, pas une garantie.

Mesuré sur 300 textes avec données personnelles et 300 sans : **52,7 % de rappel pour
0 % de fausses alertes** ; tous les e-mails, IBAN, NIR et téléphones injectés sont
repérés, aucun des 44 noms ni des 18 adresses. Combiné à l'extraction d'entités de
GLiNER2 (PyTorch, seuil 0,1, « personne » d'au moins deux mots), le rappel monte à
86,0 % pour 2,3 % de fausses alertes. En production, branchez un vrai détecteur
(Presidio, modèle NER…) avec `Orchestrator(detectors={"pii": mon_detecteur})` ou en le
déclarant sous un autre nom dans la clé `detectors`. `class` accepte toute fonction qui
**fabrique** le détecteur (appelée une fois avec `options`) :

```yaml
detectors:
  pii_ner: {class: "mon_ner:make_pii_detector", options: {threshold: 0.1}}
routing:
  detectors: [pii, pii_ner]
  constraints:
    - {when: pii, forbid: [complexe], redirect: humain}
    - {when: pii_ner, forbid: [complexe], redirect: humain}
```

La NER GLiNER2 n'existe qu'avec PyTorch (les têtes d'extraction ne sont pas dans
l'export ONNX). Un label binaire « contient des données personnelles » classé par le
routeur sépare mal (95 % de rappel pour 26 % de fausses alertes) : ne l'utilisez pas seul.

Une contrainte est **active** quand son drapeau (`when`) est levé. Toutes les contraintes
actives sont appliquées **ensemble**, leur ordre est sans effet :

1. l'**union** des labels interdits par les contraintes actives est calculée et leur
   probabilité est mise à zéro ;
2. la masse d'origine de chaque label interdit est transférée **une seule fois**, sur le
   `redirect` de la première contrainte active qui l'interdit, et **seulement si ce
   `redirect` n'est pas lui-même interdit** ; sinon (ou sans `redirect`) elle est retirée,
   ce qui pousse vers le repli ;
3. la sélection ne considère que les labels non interdits ; si tous le sont → `fallback`
   (raison `all_forbidden`).

**Validation au chargement.** Un `redirect` ne peut viser aucun label interdit par une
contrainte du même point, elle-même comprise, **quel que soit son drapeau** : les
détecteurs sont des fonctions arbitraires du texte et deux drapeaux différents peuvent se
lever sur le même texte (une adresse e-mail et un secret, par exemple). Une telle
configuration lève `ConfigError`. Si vous avez besoin d'interdire le label cible dans un
autre cas, retirez le `redirect` (la masse est alors retirée et la demande part
probablement au repli). Un point construit directement en Python n'est pas validé ainsi,
mais la porte reste sûre (étapes 1 à 3 et garde-fou final).

### The built-in `gliner-entities` detector (0.5.0)

The `pii` detector sees no names and no postal addresses (0/44 injected names and 0/18
addresses in the GLiNER study). `gliner-entities` keeps the `pii` rules and adds a
GLiNER2 entity extraction pass (PyTorch, extra `gliner`), declared without any code:

```yaml
detectors:
  pii_ner: {type: gliner-entities}           # measured defaults
routing:
  detectors: [pii, pii_ner]
  constraints:
    - {when: pii_ner, forbid: [simple, complexe], redirect: humain}
```

A text is flagged when the `pii` rules match (then the model is not called) **or** when
GLiNER2 finds an entity of one of the types with a confidence ≥ `threshold`; an entity of
the `person_label` type needs at least `min_person_words` words.

| Option | Default | Meaning |
|---|---|---|
| `model` | `fastino/GLiNER2.5-multi-Decide` | GLiNER2 model (Hugging Face repository or local path) |
| `threshold` | `0.1` | minimum entity confidence, in ]0, 1] |
| `min_person_words` | `2` | words required for a person (single first names, artists and wake words were the main false alarms) |
| `entities` | 8 French types | `{type: description}` sent to GLiNER2: personne, email, telephone, adresse, iban, numero_securite_sociale, carte_bancaire, numero_identite |
| `person_label` | `personne` | type filtered by `min_person_words` (`null`: no filter) |
| `backend` | `torch` | `onnx` is **refused at load time**: the GLiNER2 ONNX export has no entity (span) head |
| `device`, `threads` | `cpu`, unchanged | PyTorch device and threads (`torch.set_num_threads`, process-wide) |

Measured with the defaults in the GLiNER study (French; 300 texts with personal data,
300 MASSIVE sentences without): recall 258/300 (86.0 %) for 7/300 (2.3 %) false alarms,
against 52.7 % recall and 0 false alarm for the `pii` rules alone; with `threshold: 0.2`,
74.7 % for 1.0 %. Single first names are mostly missed on purpose (14/60 detected with
`min_person_words: 2`). Cost: the model is loaded on first use (about 1.8 GB, 12 s on our
machine) and an extraction took 190 to 940 ms on a CPU; texts matched by the rules cost
no model pass. The options are checked when the configuration loads; the model is loaded
by the first detection, `petri-decide verify` (control examples) or
`petri-decide doctor --load-models`. If the model fails during a run, the decision goes
to the fallback with the reason `router_error` (fail-closed).

Declared under the name `pii`, it **replaces** the built-in detector, which is safe: it
is strictly stronger (the rules always run first):

```yaml
detectors:
  pii: {type: gliner-entities, options: {threshold: 0.15}}
```

## Seuils par label

Exigez une confiance élevée pour les routes automatiques et acceptez une confiance basse
pour la route humaine :

```yaml
labels:
  self_service: {transition: route_self, tau: 0.85, description: "..."}
  securite:     {transition: route_secu, tau: 0.50, description: "..."}
```

## Prédiction conforme (recommandé en production)

Un seuil `tau` choisi à la main ne dit rien du taux d'erreur réel. La prédiction conforme
calibre un seuil sur des exemples étiquetés et donne une **garantie** : la bonne route
appartient à l'ensemble prédit avec une probabilité d'au moins `1 - alpha`, quel que soit
le routeur, tant que la production ressemble aux données de calibration.

- ensemble à **un** label correctement calibré → route automatique
  (raison `conformal_singleton`) ;
- **toutes** les routes interdites par les contraintes actives → `fallback`
  (`all_forbidden`, comme en mode `tau`) : repli imposé par une règle, à distinguer des
  replis par incertitude ci-dessous (en 0.4.0, ce cas sortait en `conformal_empty`) ;
- ensemble vide → `fallback` (`conformal_empty`) ;
- ensemble à plusieurs labels → `fallback` (`conformal_ambiguous`) ;
- ensemble qui contient un label **sous-calibré** → `fallback`
  (`conformal_undercalibrated`), même s'il est réduit à ce label.

Les labels interdits par une contrainte active sont retirés de l'ensemble prédit
(`prediction_set` dans la décision et l'audit est l'ensemble **après** ce retrait). La
présence d'un label sous-calibré est vérifiée **avant** ce retrait : un label sous-calibré
est toujours inclus, il envoie donc au repli même quand il est interdit pour ce texte.

La calibration mesure le **routeur seul** (probabilités brutes, sans détecteur ni
contrainte) : la garantie porte sur le routeur, et les contraintes restent appliquées à
chaque décision. Voir [Guide de calibration](calibration.md#ce-que-mesure-la-calibration--le-routeur-seul).

```bash
petri-decide calibrate workflow.yaml calibration.jsonl --conformal --alpha 0.05 \
    --mode mondrian --out tri.json --eval evaluation.jsonl
```

puis, dans le point de décision : `conformal: tri.json`.

- `mondrian` (défaut) : un seuil par label, garantie **par label**, à préférer pour les
  routes critiques. Il faut au moins `⌈(1 - α) / α⌉` exemples par label (19 pour
  α = 0,05, 9 pour α = 0,1) ; sinon le seuil du label est nul, il est toujours inclus et
  **tout ensemble qui le contient part au repli** : en pratique le point entier part au
  repli jusqu'à une recalibration avec assez d'exemples (sûr par défaut). La commande
  l'indique.
- `global` : un seul seuil, garantie en moyenne seulement. Avec moins de `⌈(1 - α) / α⌉`
  exemples au total, tout part au repli.

En pratique, `⌈(1 - α) / α⌉` est un minimum théorique : avec 7 à 8 exemples par label à
α = 0,1, **0 %** des demandes ont été routées automatiquement (mesuré, GLiNER, 12 labels),
et à α = 0,2 les singletons n'étaient justes qu'à 46 %. Préférez `--mode global` tant que
vous avez moins de ~30 exemples par label ; en global, sur les mêmes données, la couverture
mesurée était de 88,3 % pour 90 % visés.

Un label est **sous-calibré** si son seuil est nul, ou si `counts` du fichier de
calibration indique moins de `⌈(1 - α) / α⌉` exemples pour lui (un label absent de
`counts` compte pour 0) ; si `counts` est absent du fichier, seul le seuil nul compte. Le
format du fichier (`petri-decide/conformal@1`) est inchangé. Le « routage auto » affiché
par `calibrate --eval` applique la même règle.

À faire : évaluer sur un jeu **séparé** (`--eval`), recalibrer à chaque changement de
modèle, de descriptions de labels, de quantification (INT8) ou de type de demandes.
L'empreinte de la calibration est tracée dans la provenance et dans l'empreinte de
configuration : un checkpoint créé avec une autre calibration n'est pas repris par défaut.

## Balayage de `tau`

Démarche complète (descriptions adaptées à GLiNER, jeux étiquetés, choix et contrôle de
`tau`) : [Guide de calibration](calibration.md).

```bash
petri-decide calibrate workflow.yaml etiquetees.jsonl
```

affiche le nombre d'exemples **exploitables** (les entrées malformées, qui ne seraient
jamais routées, sont comptées à part) puis, pour chaque seuil, le **routage auto** (part
décidée sans repli, aussi appelée couverture du routage), l'exactitude sur cette part et
le taux de repli. Les labels qui ont leur propre `tau` le gardent.

Avec `--target-accuracy 0.9` (ou `90`), la commande **recommande** le `tau` qui route le
plus de demandes automatiquement tout en gardant au moins 90 % d'exactitude sur la part
routée (à égalité, le plus élevé), et l'indique à recopier dans la configuration. En
dessous de 30 exemples routés, l'estimation est signalée comme peu fiable. `--json`
donne le tableau, la recommandation et les avertissements pour un script
(`petri_decide.routing.calibration.recommend_tau` en Python).

Ne confondez pas ce « routage auto » avec la **couverture conforme** affichée par
`--conformal --eval` (part des exemples dont le label vrai est dans l'ensemble prédit,
cible ≥ 1 − α). L'évaluation doit se faire sur un jeu **disjoint** du jeu de calibration :
la commande signale les exemples communs (couverture alors optimiste) ;
`routing.calibration.shared_examples(calibration, evaluation)` fait le même contrôle en
Python.

## Routeurs

- `keyword` : sans dépendance, pour prototyper et tester. Les mots-clés sont des préfixes
  de mots insensibles à la casse (`compar` reconnaît « comparer », « comparaison »).
- `gliner` : GLiNER2.5-Decide via `gliner2` et PyTorch, exécuté localement
  (`pip install "petri-decide[gliner]"`, qui installe `gliner2[local]` : PyTorch,
  `transformers` < 5, `peft`).
- `gliner-onnx` : export ONNX, onnxruntime sans PyTorch (`pip install
  "petri-decide[onnx]"`). Restez sur le modèle **fp32** (`model.onnx`, défaut) : voir
  [INT8](#int8--à-éviter-avec-lexport-multilingue).
- `python` : votre routeur, déclaré dans le YAML (voir [Détecteurs maison](#détecteurs-maison))
  ou passé en Python ; tout objet qui a `probabilities(text, labels, instruction)`.

**Few-shot (`few_shot`, depuis 0.4.1).** Les `examples` d'un point sont d'abord des
**contrôles** (`verify`, `doctor`). Avec `router: {type: gliner | gliner-onnx, …,
few_shot: true}`, les exemples dont `expect` est un label (pas `fallback`) sont aussi
placés dans le prompt du modèle (`[EXAMPLE] texte [OUTPUT] label`), de façon identique
pour les deux routeurs (ONNX et PyTorch donnent les mêmes probabilités à 2e-6 près,
mesuré). Désactivé par défaut : en 0.4.0, `gliner` les injectait toujours et
`gliner-onnx` jamais ; et, mesuré sur le workflow de référence (export ONNX
GLiNER2.5-multi-Decide), injecter ses deux exemples de contrôle fait passer l'exactitude
de 28/30 à 15/30 (12/15 à 6/15 sur le jeu de contrôle), tout en rendant ces contrôles
circulaires. Activez-le seulement si une mesure sur **vos** jeux étiquetés le justifie,
puis **recalibrez**. Un export ONNX dont le runtime (`gliner_onnx.py`) n'accepte pas
`examples` est refusé avec `few_shot: true` (il était ignoré en silence) ;
`petri-decide doctor` indique ce que voit le modèle.

Une dépendance absente lève une `ConfigError` qui nomme le module manquant et l'extra à
installer.

**Chargement à la demande, modèle partagé.** Construire un routeur `gliner` ou
`gliner-onnx` ne vérifie que les dépendances et les fichiers de l'export (erreur claire
immédiate si `model.onnx` ou `tokenizer.json` manque) ; le modèle (plusieurs secondes)
est chargé au premier texte routé, ou tout de suite avec `router.load()`. Les routeurs
qui désignent le même modèle (même export et même `model_file`, ou même dépôt et même
`device`) partagent une seule instance dans le processus, y compris entre plusieurs
`Orchestrator` construits sur la même configuration. `shared=False` donne une instance
propre ; `petri_decide.routing.clear_shared_models()` libère la mémoire.

Un routeur passé en Python remplace celui de la configuration, pour un point ou pour tous :

<!-- doc-test: fragment (variables du contexte : cfg, MonScoring) -->
```python
from petri_decide import GlinerRouter, Orchestrator

Orchestrator(cfg, router={"tri": GlinerRouter(threads=4), "decision": MonScoring()})
```

## Régler un routeur GLiNER : ce qu'il faut savoir

Constats **mesurés** le 8 octobre 2026 avec GLiNER2.5-multi-Decide (export ONNX fp32 et
PyTorch), sur 180 phrases françaises de MASSIVE 1.1 (12 intentions, 15 par intention),
sauf mention contraire. Ce sont des ordres de grandeur sur des commandes vocales courtes :
**mesurez sur vos données** (voir le [Guide de calibration](calibration.md)).

### Ce que voit le modèle

GLiNER lit **une seule séquence** : `route: <instruction>`, chaque label avec sa
description, puis le texte (mis en minuscules). Conséquences :

- **task name**: `route` by default; since 0.5.0 it can be changed with
  `router: {task: intent}` (both GLiNER routers). It is part of what the model reads:
  measure and recalibrate after a change;
- **empty instruction**: the `gliner` router (PyTorch) sends no instruction, while the
  `gliner-onnx` router sends `Which label fits?` (historical default, kept so that existing
  calibrations stay valid). Since 0.5.0, `router: {default_instruction: ""}` on
  `gliner-onnx` sends no instruction either, so that both routers build exactly the same
  prompt (or set the same `default_instruction` text on both). Better still, **always set
  `instruction`**, in the language of the requests; its measured effect is small (3 to 4
  points at most); `petri-decide doctor` points out a `gliner-onnx` point that relies on
  the historical default;
- **reserved markers**: `(`, `)`, `[P]`, `[L]`, `[C]`, `[E]`, `[R]`, `[DESCRIPTION]`,
  `[EXAMPLE]` and `[OUTPUT]` belong to the GLiNER2 prompt syntax. The loader refuses
  parentheses in label names and descriptions for every router, and since 0.5.0 refuses
  all these markers in the `instruction`, the label descriptions and the few-shot example
  texts of a GLiNER point (gliner2 refuses them too; see [migration](migration-0.5.md));
- les descriptions s'ajoutent au prompt : 12 labels décrits = 337 jetons de schéma pour
  ~15 jetons de phrase. Plus il y a de labels décrits, plus c'est lent et moins c'est
  juste (60 intentions décrites : 36,8 % d'exactitude et ~3,6 s par message ; 60 noms
  seuls : 55,2 %).

### Longueur des textes : baissez `max_chars`

Le modèle juge **le texte entier**. Une demande courte noyée dans 100 mots hors sujet
(~300 jetons) a changé de décision ; à ~2 500 jetons, un message a coûté 13,6 s.
Since 0.5.0 a `gliner` or `gliner-onnx` point loaded from a configuration defaults to
`max_chars: 2000` (20000 before, still the default of the other routers), and `verify`
(hence `doctor`) warns when a GLiNER point accepts more than 2000 characters. For short
requests, a lower value (around 1,000 characters) is better; a longer text becomes a
malformed input (transition `error`, to send to review); for e-mails or documents,
extract the request first. To keep the 0.4 limit, write `max_chars: 20000` on the point
(the warning stays).

### INT8 : à éviter avec l'export multilingue

Mesuré sur `model_int8.onnx` contre `model.onnx` (fp32) : même meilleur label pour
35,6 % des phrases seulement, exactitude 38,3 % contre 59,4 % ; plus rapide (217 ms
contre 399 ms par message) et plus léger (797 Mo contre ~1,5 Go). L'ordre des labels
change : **recalibrer ne suffit pas**. Gardez `model_file: model.onnx` (défaut). PyTorch
et ONNX fp32 donnent les mêmes logits (écart ≤ 5e-5).

Since 0.5.0, `petri-decide doctor` warns when a `gliner-onnx` point uses an INT8 file (a
`model_file` whose name contains `int8`), and the router logs the same warning at
construction (logger `petri_decide.routing.gliner`). To measure your own export,
`petri-decide doctor workflow.yaml --compare-quantized` loads the fp32 and INT8 models and
runs the point's `examples` through both: same best label count and largest probability
gap. A disagreement is an **error** when the configured model is INT8 (exit code 1) and a
warning when it is fp32. With the reference workflow's 3 examples on the multilingual
export: same best label 2/3, largest gap 0.149. Three examples are a smoke test, not a
measurement: compare the accuracy on a labeled set before using INT8.

### Threads

`gliner` accepte `threads` (`torch.set_num_threads`, réglage global du processus).
Since 0.5.0, `gliner-onnx` accepts `threads` too: onnxruntime intra-op threads for this
session only (`SessionOptions.intra_op_num_threads`); without it onnxruntime uses all
cores, which hurts on a shared machine. The export's `GlinerOnnx` must accept a
`threads` argument (the reference `gliner_onnx.py` does); otherwise loading fails with a
`ConfigError` instead of silently ignoring the setting. Routers with different `threads`
values do not share a session.

```yaml
router: {type: gliner-onnx, export_dir: ./export_multi, threads: 3}
```

### Label bias and temperature

Since 0.5.0 two opt-in point keys correct the probabilities of any router before the
gate uses them: `bias` (per-label offsets fitted on unlabeled texts with
`petri-decide fit-bias`) and `temperature` (`softmax(z / T)`, fitted with
`petri-decide calibrate --fit-temperature`). On the study's sample, the bias fitted
without labels raised the accuracy of French names with descriptions from 59.4 % to
75.6 %, and the fitted temperature was below 1 (under-confident softmax). Details,
measurements and limits: [Calibration](calibration.md#optional-per-label-bias-and-temperature-050).

### Why there is no multi-label mode

GLiNER2 can score labels independently (a sigmoid per label, several labels per text).
petri-decide does not expose it, on purpose: a decision point consumes **one** token
and fires **one** route, the gate's contract is "probabilities in [0, 1], sum ≤ 1", and
both the `tau` threshold and the conformal guarantee are defined for one true label per
text. Independent scores would break the sum contract and the guarantee. When a text
can carry several intents, model them as separate decision points (each with its own
labels and fallback), or route to a human review when the conformal set has several
labels (`conformal_ambiguous`).

## Plusieurs points de décision

`routing` accepte une liste. Exemple : tri à l'entrée, puis décision sur la synthèse
produite après un fan-in (`examples/claims/claims.yaml`) :

```yaml
- name: decision
  source: decision
  field: synthese          # écrit par l'exécutant de synthèse (store: synthese)
  fallback: route_investigate
```

Si `field` est absent de `task.data`, l'entrée est malformée (transition `error` du
point, sinon `MalformedInput`).

## Entrée malformée, routeur en panne

- **Entrée malformée** (vide, caractères de contrôle, trop longue, `field` absent) : la
  décision prend la transition `error` du point. Sans `error`, le run s'arrête avec
  `MalformedInput` ; `verify` le signale par un avertissement (« point … sans transition
  error »). Déclarez `error` pour que tout run se termine dans un état final.
- **Routeur en panne ou hors contrat** pendant un run (exception, probabilités hors
  `[0, 1]`, somme > 1, labels manquants : `ContractViolation`) : le run ne s'arrête plus.
  La décision part au **repli** du point (`fallback`, raison `router_error`) : la demande
  n'y est pour rien, elle est confiée à la voie prudente (souvent un humain) plutôt que
  rejetée. L'événement `decision` porte `error_type` et `error_hash` (jamais le message),
  et le message est ajouté à `result.errors`. `Orchestrator.decide()` (et `petri-decide
  try`) lève toujours l'exception, pour diagnostiquer le routeur.
