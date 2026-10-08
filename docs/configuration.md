# Référence de configuration

Formats : `dict` Python, `.json`, `.yaml`/`.yml` (PyYAML est installé avec le cœur depuis 0.4). Toute incohérence lève
`ConfigError` au chargement avec le chemin de la clé fautive. **Les clés inconnues sont
refusées.** **Une clé présente deux fois dans un même objet est refusée** (YAML : avec
ligne et colonne des deux occurrences ; la fusion YAML `<<` reste permise) : sans ce
contrôle, la seconde écraserait silencieusement la première (deux transitions de même
nom n'en feraient qu'une). Les chemins relatifs sont résolus depuis le dossier du fichier.

Exemple commenté : [`examples/workflow.yaml`](../examples/workflow.yaml).

## Racine

| Clé | Description |
|---|---|
| `name`, `description`, `version` | informatif |
| `net` | le réseau (obligatoire) |
| `routing` | un point de décision (objet) ou plusieurs (liste) |
| `executors` | `nom: {type, ...}` |
| `humans` | `relecteur: {type, ...}` ; `human` (un seul objet) = relecteur `default` |
| `detectors` | détecteurs maison : `nom: {class: "module:Classe", options: {...}}` ou `nom: {callable: "module:fonction"}` ; built-in type (0.5.0): `nom: {type: gliner-entities, options: {...}}` ([details](routing.md#the-built-in-gliner-entities-detector-050)) ; chacun doit être utilisé par un point ([détails](routing.md#détecteurs-maison)) |

## `net`

| Clé | Défaut | Description |
|---|---|---|
| `places` | — | liste des places (identifiants uniques) |
| `initial` | `{}` | marquage initial, ex. `{request: 1, budget_llm: 2}` |
| `terminal` | — | places finales ; elles ne peuvent pas être consommées |
| `budgets` | `[]` | `[{pool, used}]` : invariant `pool + used` constant, prouvé |
| `max_fires` | `30` | garde-fou ; `verify` prouve qu'il n'est jamais atteint |
| `max_calls` | aucun | borne sur les appels de modèle d'un run, prouvée par `verify` |
| `parallel` | `true` | exécutants indépendants d'un même pas en parallèle |
| `transitions` | — | `nom: {...}` ; l'ordre de déclaration départage les égalités |

### Transition

| Clé | Description |
|---|---|
| `pre`, `post` | jetons consommés / produits (`{place: poids}`, poids ≥ 1) ; `pre` non vide |
| `priority` | entier, plus grand = choisi d'abord (défaut 0) |
| `hook` | appelé après le tir : intégré (`normalize_whitespace`), fourni en Python, ou `module:fonction`. S'il lève une exception, le run continue : événement d'audit `hook_failed` (type et empreinte de l'erreur) et message dans `result.errors` |
| `executor` | nom d'un exécutant → transition `execute` |
| `max_calls` | appels de modèle autorisés par exécution (défaut 1 ; 0 pour du code pur) |
| `store` | clé de `task.data` où écrire la sortie |
| `on_failure` | issue tirée si l'exécutant échoue (même `pre` obligatoire) |
| `outcomes` | `{nom: transition}` : issues métier typées (même `pre` obligatoire) |
| `human` | `approve` ou `reject` ; il faut exactement une paire par `pre` et relecteur |
| `reviewer` | relecteur de la revue (défaut `default`) |

## `routing` (point de décision)

| Clé | Défaut | Description |
|---|---|---|
| `name` | `route` | nom du point (unique) |
| `source` | `request` | place où la décision est prise (une seule par point) |
| `field` | aucun | le routeur lit `task.data[field]` au lieu du texte |
| `labels` | — | `nom: {transition, description, keywords, tau}` |
| `fallback` | — | route de repli ; son `pre` doit valoir exactement `{source: 1}` |
| `error` | aucun | route des entrées malformées (sinon `MalformedInput`) ; même règle |
| `tau` | `0.75` | seuil de confiance dans [0, 1] |
| `conformal` | aucun | fichier de calibration conforme (remplace `tau`) |
| `instruction` | `""` | question posée au classifieur |
| `detectors` | `[pii]` | drapeaux calculés sur l'entrée : `pii` intégré, ou détecteur déclaré dans la clé racine `detectors` |
| `constraints` | `[]` | `{when, forbid, redirect}` ; `redirect` ne peut viser aucun label interdit par une contrainte du point ([détails](routing.md#contraintes)) |
| `router` | `{type: keyword}` | `keyword`, `gliner`, `gliner-onnx` ou `python` + paramètres |
| `examples` | `[]` | `{text, expect}` (label ou `fallback`) : contrôles de `verify` ; few-shot GLiNER seulement avec `router.few_shot: true` |
| `whitespace_is_corruption` | `false` | espaces multiples = entrée corrompue (prose uniquement) |
| `max_chars` | `20000` (`2000` for a `gliner` / `gliner-onnx` point, 0.5.0) | au-delà, l'entrée est malformée ; `verify` warns when a GLiNER point accepts more than 2000 |
| `temperature` | `1.0` | 0.5.0, opt-in: `T` in ]0, 100] applied to the router probabilities (`< 1` sharpens); see [Calibration](calibration.md#optional-per-label-bias-and-temperature-050) |
| `bias` | none | 0.5.0, opt-in: per-label offsets, inline `{label: number}` (every label) or a file written by `petri-decide fit-bias` |

Chaque route doit consommer exactement 1 jeton de la source. Une route appartient à un
seul point. Les caractères `(` et `)` sont interdits dans les noms et descriptions de
labels (réservés par GLiNER2). For a GLiNER point (0.5.0), the instruction, the label
descriptions and the few-shot example texts may not contain any GLiNER2 reserved marker
(`(`, `)`, `[P]`, `[L]`, `[C]`, `[E]`, `[R]`, `[DESCRIPTION]`, `[EXAMPLE]`, `[OUTPUT]`). Pour un routeur GLiNER, `instruction` et `max_chars` ont
un effet mesuré sur la qualité et la latence : voir
[Régler un routeur GLiNER](routing.md#régler-un-routeur-gliner--ce-quil-faut-savoir).

### Label (`labels.<nom>`)

| Clé | Défaut | Description |
|---|---|---|
| `transition` | — | route tirée quand ce label est choisi (obligatoire, transition existante) |
| `description` | `""` | texte lu par les routeurs GLiNER (voir le [Guide de calibration](calibration.md)) |
| `keywords` | `[]` | mots-clés du routeur `keyword` : préfixes de mots, insensibles à la casse |
| `tau` | `tau` du point | seuil propre à ce label, dans [0, 1] |

### Contrainte (`constraints[i]`)

| Clé | Description |
|---|---|
| `when` | drapeau qui active la contrainte : un nom de la liste `detectors` du point (obligatoire) |
| `forbid` | liste non vide de labels du point, interdits quand le drapeau est levé |
| `redirect` | label qui reçoit la probabilité des labels interdits (facultatif ; ne peut viser aucun label interdit par une contrainte du point) |

### Exemple de contrôle (`examples[i]`)

| Clé | Description |
|---|---|
| `text` | texte de la demande |
| `expect` | label attendu, ou `fallback` si la demande doit partir au repli |

### Routeurs

| `type` | Paramètres |
|---|---|
| `keyword` | `prior`, `weight` (3.0), `ambiguity`, `ambiguity_temperature` (2.0) |
| `gliner` | `model` (`fastino/GLiNER2.5-multi-Decide`), `device` (`cpu`), `threads`, `few_shot` (`false`), `task` (`route`), `default_instruction` (`""`: none) |
| `gliner-onnx` | `export_dir` (obligatoire), `model_file` (`model.onnx`), `few_shot` (`false`), `threads` (onnxruntime default), `task` (`route`), `default_instruction` (`Which label fits?`; `""`: none, like `gliner`) |
| `python` | `class` (obligatoire, `"module:Classe"`, hors bibliothèque standard), `options` (arguments nommés) ; l'instance doit avoir `probabilities(text, labels, instruction)` |

## `executors`

| `type` | Paramètres |
|---|---|
| `echo` | — |
| `python` | `callable: "module:fonction"` (le dossier de la configuration est importable) |
| `openai` | `model`, `base_url`, `api_key_env`, `instructions`, `output_type` (`module:Classe`), `temperature`, `max_tokens`, `timeout` (60 s, total), `settings`, `json_mode`, `headers` ; alias : `system`, `output_model`, `extra_body` |
| `pydantic-ai` | mêmes clés que `openai` (sauf `json_mode`, `headers`) ; alias : `system`, `output_model` |

Les exécutants passés en Python (`Orchestrator(executors=...)`) remplacent ceux de la
configuration. Un exécutant fourni mais non référencé est une erreur (faute de frappe).

> **Une configuration est du code.** `callable`, `output_model`, `output_type` et les
> hooks désignent des modules Python qui sont **exécutés** au chargement ; de même, un
> export `gliner-onnx` contient un `gliner_onnx.py` exécuté. Ne chargez que des
> configurations et des exports de confiance.
>
> Le dossier de la configuration n'est cherché **que pendant l'import** de ces modules
> (`sys.path` est restauré ensuite) : un fichier placé à côté ne masque pas un module du
> même nom pour le reste du processus. Faites donc les imports de vos modules locaux en
> tête de fichier. Deux configurations dont les dossiers contiennent chacun un module du
> même nom (`tools.py`) sont signalées par une `ConfigError` (« conflit de nom ») au
> lieu de partager silencieusement le premier chargé.

## `humans`

| `type` | Paramètres |
|---|---|
| `approve_all` | — (défaut pour le relecteur `default` uniquement) |
| `reject_all` | — |
| `reject_if_matches` | `pattern` : expression régulière cherchée dans le texte et la sortie |
| `interactive` | — (terminal) |

Un relecteur nommé sans politique est refusé : aucune approbation silencieuse.

**`approve_all` n'est pas une relecture.** Le relecteur `default` sans configuration
approuve tout, pour que le workflow de référence tourne d'emblée ; `verify` (et
`petri-decide verify`) affiche alors un avertissement, de même pour tout relecteur
configuré en `approve_all`. En production, choisissez `interactive`,
`reject_if_matches` ou votre propre politique (`Orchestrator(human=...)`).

**En ligne de commande (`petri-decide run` / `resume`)**, l'approbation automatique
*implicite* est refusée (code 2) : un relecteur absent de `humans` exige
`--allow-approve-all`. Un `type: approve_all` écrit dans la configuration reste accepté —
c'est un choix explicite et versionné — avec un avertissement sur la sortie d'erreur à
chaque exécution. L'API Python ne change pas (seul `verify()` avertit).

**Abandon après échec.** Un run peut atteindre une place terminale alors que la dernière
exécution d'un exécutant a échoué (par exemple `give_up` après les reprises, puis
approbation automatique) : `result.warnings` le signale (« … la dernière exécution de
run_llm a échoué (abandon après échec) … »), ainsi que `extra.last_execution_failed` de
l'événement `run_finished`. Testez `result.warnings` ou `result.errors` avant d'utiliser
`result.output`.
