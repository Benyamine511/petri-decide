# Référence de l'API

<!-- Page générée par scripts/gen_api_doc.py : ne pas modifier à la main. -->

Tout ce qui est listé ici forme l'API **publique** ; les noms commençant par `_` sont
internes. Les changements de l'API publique sont consignés dans le
[CHANGELOG](../CHANGELOG.md). Chaque entrée reprend la signature et la première phrase
de la docstring : `help(petri_decide.Orchestrator)` (ou l'infobulle de votre éditeur)
donne la documentation complète, avec les paramètres (`Args:`) et souvent un exemple
exécutable.

Les guides expliquent comment combiner ces objets : [Démarrage](getting-started.md),
[Concepts](concepts.md), [Configuration](configuration.md).

## `petri_decide`

Point d'entrée : tout ce qu'un utilisateur importe d'habitude (`from petri_decide import ...`).

### `ApproveAll`

*classe* — `petri_decide.ApproveAll`

```text
ApproveAll()
```

Approuve tout (valeur par défaut, pratique pour les essais).

### `AuditEvent`

*classe* — `petri_decide.AuditEvent`

```text
AuditEvent(run_id: str, seq: int, ts: float, kind: str, input_hash: str, config_hash: str, transition: str | None = None, point: str | None = None, label: str | None = None, score: float | None = None, reason: str | None = None, flags: tuple[str, ...] = (), content_hash: str | None = None, output_hash: str | None = None, error_type: str | None = None, error_hash: str | None = None, latency_ms: float | None = None, calls: int | None = None, final_state: str | None = None, extra: dict[str, Any] = <factory>, prev_hash: str | None = None, hash: str | None = None)
```

Un événement de la trace d'un run.

### `AuditSink`

*protocole* — `petri_decide.AuditSink`

Destination des événements d'audit (fichier, base, OpenTelemetry...).

### `AuditVerification`

*classe* — `petri_decide.AuditVerification`

```text
AuditVerification(ok: bool, keyed: bool, events: int, runs: Mapping[str, str], errors: tuple[str, ...] = (), warnings: tuple[str, ...] = (), interrupted: Mapping[str, int] = <factory>, file_mode: str = 'inconnu', key_missing: bool = False)
```

Résultat de `verify_audit`.

### `BudgetExceeded`

*exception* — `petri_decide.BudgetExceeded`

Un exécutant a dépassé le nombre d'appels autorisé par `max_calls`.

### `BudgetExceededError`

*exception* — `petri_decide.BudgetExceededError`

Alias of `BudgetExceeded` (the same class).

### `BUILTIN_HOOKS`

*constante* — `petri_decide.BUILTIN_HOOKS`

Clés : `normalize_whitespace`

### `calibrate_conformal`

*fonction* — `petri_decide.calibrate_conformal`

```text
calibrate_conformal(gate: DecisionGate, samples: Iterable[LabeledSample], *, alpha: float = 0.1, mode: Mode = 'mondrian') -> ConformalCalibration
```

Calibre les seuils conformes d'un point sur les probabilités **brutes** de son routeur.

### `CheckpointError`

*exception* — `petri_decide.CheckpointError`

Checkpoint illisible, incompatible avec la configuration ou non sérialisable.

### `CheckpointStore`

*protocole* — `petri_decide.CheckpointStore`

Contrat d'un stockage de checkpoints.

### `ConfigError`

*exception* — `petri_decide.ConfigError`

Configuration invalide. Le message indique le chemin de la clé fautive.

### `ConformalCalibration`

*classe* — `petri_decide.ConformalCalibration`

```text
ConformalCalibration(alpha: float, mode: Mode, labels: tuple[str, ...], qhat: Mapping[str, float], counts: Mapping[str, int], point: str = '', warnings: tuple[str, ...] = ())
```

Seuils conformes d'un point de décision (sérialisable en JSON).

### `ContractViolation`

*exception* — `petri_decide.ContractViolation`

Un composant branché (routeur, exécutant) ne respecte pas son contrat.

### `ContractViolationError`

*exception* — `petri_decide.ContractViolationError`

Alias of `ContractViolation` (the same class).

### `DbApiAuditSink`

*classe* — `petri_decide.DbApiAuditSink`

```text
DbApiAuditSink(connect: Callable[[], Any], *, table: str = 'petri_decide_audit', paramstyle: str = 'qmark')
```

Écrit les événements dans une table SQL via n'importe quel pilote DB-API 2.0.

### `Decision`

*classe* — `petri_decide.Decision`

```text
Decision(point: str, transition: str, label: str | None, score: float | None, reason: str, probabilities: Mapping[str, float], flags: tuple[str, ...], prediction_set: tuple[str, ...] | None, content_hash: str)
```

Résultat d'une décision, sans le texte (seulement son empreinte).

### `DecisionGate`

*classe* — `petri_decide.DecisionGate`

```text
DecisionGate(point: DecisionPoint, router: Router, detectors: Mapping[str, Detector])
```

Applique le pipeline de décision d'un `DecisionPoint` avec un routeur.

### `DecisionPoint`

*classe* — `petri_decide.DecisionPoint`

```text
DecisionPoint(name: str, source: str, labels: tuple[LabelSpec, ...], fallback: str, error: str | None = None, field: str | None = None, tau: float = 0.75, instruction: str = '', detectors: tuple[str, ...] = ('pii',), constraints: tuple[Constraint, ...] = (), router: Mapping[str, Any] = <factory>, examples: tuple[Example, ...] = (), whitespace_is_corruption: bool = False, max_chars: int = 20000, conformal: ConformalCalibration | None = None, temperature: float = 1.0, bias: Mapping[str, float] = <factory>)
```

Configuration complète d'un point de décision.

### `EchoExecutor`

*classe* — `petri_decide.EchoExecutor`

```text
EchoExecutor()
```

Renvoie le texte de la demande : pour les essais à blanc et les tests.

### `evaluate_conformal`

*fonction* — `petri_decide.evaluate_conformal`

```text
evaluate_conformal(calibration: ConformalCalibration, samples: Iterable[tuple[Mapping[str, float], str]]) -> ConformalReport
```

Évalue une calibration ; à faire sur des exemples **non** utilisés pour la calibrer.

### `example_config`

*fonction* — `petri_decide.example_config`

```text
example_config() -> Path
```

Chemin du workflow de référence fourni avec le paquet (sans clé ni modèle).

### `ExecutionError`

*exception* — `petri_decide.ExecutionError`

Échec récupérable d'un exécutant : le réseau tire alors `on_failure`.

### `Executor`

*protocole* — `petri_decide.Executor`

Contrat d'un exécutant.

### `FileCheckpointStore`

*classe* — `petri_decide.FileCheckpointStore`

```text
FileCheckpointStore(directory: str | Path)
```

Un fichier JSON par run, écrit de façon atomique (fichier temporaire puis renommage).

### `fit_conformal`

*fonction* — `petri_decide.fit_conformal`

```text
fit_conformal(samples: Iterable[tuple[Mapping[str, float], str]], labels: Sequence[str], *, alpha: float = 0.1, mode: Mode = 'mondrian', point: str = '') -> ConformalCalibration
```

Calibre les seuils à partir de `(probabilités, label vrai)`.

### `fit_label_bias`

*fonction* — `petri_decide.fit_label_bias`

```text
fit_label_bias(gate: DecisionGate, texts: Iterable[str]) -> LabelBias
```

Per-label offsets that remove the router's systematic preference, without labels.

### `GlinerEntitiesDetector`

*classe* — `petri_decide.GlinerEntitiesDetector`

```text
GlinerEntitiesDetector(*, model: str = 'fastino/GLiNER2.5-multi-Decide', threshold: float = 0.1, min_person_words: int = 2, entities: Mapping[str, str] | None = None, person_label: str | None = 'personne', backend: str = 'torch', device: str = 'cpu', threads: int | None = None, shared: bool = True, name: str = '')
```

`text -> bool`: the built-in `pii` rules OR a GLiNER2 entity (see the module).

### `GlinerOnnxRouter`

*classe* — `petri_decide.GlinerOnnxRouter`

```text
GlinerOnnxRouter(export_dir: str | Path, *, model_file: str = 'model.onnx', instruction: str = '', examples: Sequence[tuple[str, str]] = (), shared: bool = True, threads: int | None = None, task: str = 'route', default_instruction: str | None = None)
```

GLiNER2 exporté en ONNX, sans PyTorch (optimisé CPU).

### `GlinerRouter`

*classe* — `petri_decide.GlinerRouter`

```text
GlinerRouter(model: str = 'fastino/GLiNER2.5-multi-Decide', *, device: str = 'cpu', threads: int | None = None, examples: Sequence[tuple[str, str]] = (), shared: bool = True, task: str = 'route', default_instruction: str = '')
```

GLiNER2 via l'API `gliner2.classification` (tâche mono-label, softmax).

### `HumanPolicy`

*protocole* — `petri_decide.HumanPolicy`

Contrat d'une politique humaine.

### `Interactive`

*classe* — `petri_decide.Interactive`

```text
Interactive(ask: Callable[[str], str] = <built-in function input>, show: Callable[[str], None] = <built-in function print>)
```

Demande la validation dans le terminal (`o`, `oui`, `y`, `yes` : approuver).

### `JsonlAuditSink`

*classe* — `petri_decide.JsonlAuditSink`

```text
JsonlAuditSink(path: str | Path, *, fsync: bool = True)
```

Ajoute un événement par ligne dans un fichier JSON Lines (thread-safe).

### `KeywordRouter`

*classe* — `petri_decide.KeywordRouter`

```text
KeywordRouter(*, prior: Mapping[str, float] | None = None, weight: float = 3.0, ambiguity: Sequence[str] = (), ambiguity_temperature: float = 2.0)
```

Routeur à mots-clés (voir le module pour la formule).

### `LabelBias`

*classe* — `petri_decide.LabelBias`

```text
LabelBias(offsets: Mapping[str, float], point: str = '', samples: int = 0)
```

Per-label offsets fitted on unlabeled texts (JSON file read by the `bias` key).

### `LabelSpec`

*classe* — `petri_decide.LabelSpec`

```text
LabelSpec(name: str, transition: str, description: str = '', keywords: tuple[str, ...] = (), tau: float | None = None)
```

Un label de décision.

### `load`

*fonction* — `petri_decide.load`

```text
load(config: str | Path | dict[str, Any] | WorkflowConfig, **options: Any) -> Orchestrator
```

Charge un workflow, le **prouve**, et renvoie l'orchestrateur prêt à `run`.

### `load_config`

*fonction* — `petri_decide.load_config`

```text
load_config(source: str | Path | Mapping[str, Any], *, base_dir: str | Path | None = None) -> WorkflowConfig
```

Charge et valide une configuration.

### `MalformedInput`

*exception* — `petri_decide.MalformedInput`

Entrée de routage malformée alors qu'aucune transition `error` n'est déclarée.

### `MalformedInputError`

*exception* — `petri_decide.MalformedInputError`

Alias of `MalformedInput` (the same class).

### `MemoryAuditSink`

*classe* — `petri_decide.MemoryAuditSink`

```text
MemoryAuditSink()
```

Garde les événements en mémoire (tests, inspection interactive).

### `MemoryCheckpointStore`

*classe* — `petri_decide.MemoryCheckpointStore`

```text
MemoryCheckpointStore(*, clock: Callable[[], float] = <built-in function time>)
```

Checkpoints en mémoire (tests).

### `normalize_whitespace`

*fonction* — `petri_decide.normalize_whitespace`

```text
normalize_whitespace(task: Task) -> None
```

Hook fourni : remplace toute suite d'espaces du texte par un seul espace.

### `OpenAICompatible`

*classe* — `petri_decide.OpenAICompatible`

```text
OpenAICompatible(model: str, *, base_url: str = 'http://localhost:11434/v1', api_key: str | Secret | None = None, api_key_env: str | None = None, instructions: str | None = None, output_type: type[Any] | None = None, temperature: float | None = 0.0, max_tokens: int | None = None, settings: Mapping[str, Any] | None = None, timeout: float | None = 60.0, json_mode: bool = False, headers: Mapping[str, str] | None = None, opener: Opener | None = None, max_response_bytes: int = 10485760, system: str | None = None, output_model: type[Any] | None = None, extra_body: Mapping[str, Any] | None = None)
```

Appelle un modèle via l'API `chat/completions` compatible OpenAI.

### `Orchestrator`

*classe* — `petri_decide.Orchestrator`

```text
Orchestrator(config: str | Path | Mapping[str, Any] | WorkflowConfig, *, router: Router | Mapping[str, Router] | None = None, executors: Mapping[str, Executor] | None = None, human: HumanPolicy | Mapping[str, HumanPolicy] | None = None, detectors: Mapping[str, Detector] | None = None, hooks: Mapping[str, Hook] | None = None, audit: AuditSink | Sequence[AuditSink] = (), checkpoints: CheckpointStore | None = None, checkpoint_models: Iterable[type] = (), keep_finished_data: bool = True, retention: str | float | timedelta | None = None, audit_key: str | Secret | None = None, audit_key_env: str | None = 'PETRI_AUDIT_KEY', require_verified: bool = True, max_workers: int = 8, clock: Callable[[], float] = <built-in function time>)
```

Exécute un workflow vérifié.

### `OtelObserver`

*classe* — `petri_decide.OtelObserver`

```text
OtelObserver(tracer: Any = None, *, name: str = 'petri_decide')
```

Sink d'audit qui émet un span par événement.

### `Outcome`

*classe* — `petri_decide.Outcome`

```text
Outcome(name: str, output: Any = None)
```

Issue métier typée renvoyée par un exécutant.

### `PetriDecideError`

*exception* — `petri_decide.PetriDecideError`

Racine de toutes les erreurs du framework.

### `PydanticAIExecutor`

*classe* — `petri_decide.PydanticAIExecutor`

```text
PydanticAIExecutor(model: Any, *, base_url: str | None = None, api_key: str | Secret | None = None, api_key_env: str | None = None, output_type: Any = None, instructions: str | None = None, tools: Sequence[Any] = (), temperature: float | None = None, max_tokens: int | None = None, timeout: float | None = 60.0, settings: Mapping[str, Any] | None = None, system: str | None = None, output_model: Any = None)
```

Exécute un `pydantic_ai.Agent` avec les garanties décrites dans le module.

### `PythonExecutor`

*classe* — `petri_decide.PythonExecutor`

```text
PythonExecutor(callable_path: str, base_dir: Path | None = None)
```

Enveloppe une fonction Python `(TaskView) -> sortie` désignée par son chemin.

### `RejectAll`

*classe* — `petri_decide.RejectAll`

```text
RejectAll()
```

Rejette tout.

### `RejectIfMatches`

*classe* — `petri_decide.RejectIfMatches`

```text
RejectIfMatches(pattern: str)
```

Rejette si l'expression régulière apparaît dans le texte ou la dernière sortie.

### `Result`

*classe* — `petri_decide.Result`

```text
Result(run_id: str, final_state: str | None, path: tuple[str, ...], output: Any, outputs: Mapping[str, Any], data: Mapping[str, Any], decisions: tuple[Decision, ...], errors: tuple[str, ...], fires: int, calls: int, provenance: Mapping[str, Any], warnings: tuple[str, ...] = ())
```

Résultat d'un run.

### `Router`

*protocole* — `petri_decide.Router`

Contrat d'un routeur.

### `RunError`

*exception* — `petri_decide.RunError`

Le run ne peut pas continuer (échec sans `on_failure`, garde-fou atteint...).

### `RunLockedError`

*exception* — `petri_decide.RunLockedError`

Le run est déjà en cours d'exécution (même `run_id`, ici ou dans un autre processus).

### `Secret`

*classe* — `petri_decide.Secret`

```text
Secret(value: str)
```

Valeur secrète dont la représentation est toujours masquée.

### `sweep_tau`

*fonction* — `petri_decide.sweep_tau`

```text
sweep_tau(gate: DecisionGate, samples: Iterable[LabeledSample], taus: Sequence[float] = (0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95)) -> list[TauRow]
```

Couverture, exactitude et taux de repli pour chaque `tau`, routeur seul.

### `Task`

*classe* — `petri_decide.Task`

```text
Task(run_id: str, text: str, data: dict[str, Any] = <factory>, output: Any = None, outputs: dict[str, Any] = <factory>, errors: list[str] = <factory>)
```

État mutable d'un run (détenu par le moteur ; reçu par les hooks).

### `TaskView`

*classe* — `petri_decide.TaskView`

```text
TaskView(run_id: str, transition: str, text: str, data: Mapping[str, Any], output: Any, outputs: Mapping[str, Any], errors: tuple[str, ...], max_calls: int, _counter: CallCounter)
```

Vue en lecture seule d'un run, donnée à un exécutant ou à une politique humaine.

### `VerificationError`

*exception* — `petri_decide.VerificationError`

La preuve formelle a échoué alors que `require_verified` est actif.

### `VerificationReport`

*classe* — `petri_decide.VerificationReport`

```text
VerificationReport(states: int, violations: tuple[Violation, ...], warnings: tuple[str, ...], final_states: tuple[str, ...], max_fires_bound: int | None, max_calls_bound: int | None, smoke: tuple[SmokeResult, ...] = ())
```

Résultat de l'exploration exhaustive de l'espace d'états.

### `verify_audit`

*fonction* — `petri_decide.verify_audit`

```text
verify_audit(source: str | Path | Iterable[AuditEvent | Mapping[str, Any]], *, key: str | Secret | None = None, key_env: str | None = 'PETRI_AUDIT_KEY', allow_incomplete: bool = False) -> AuditVerification
```

Vérifie l'intégrité d'un audit : fichier JSON Lines ou suite d'événements.

### `verify_net`

*fonction* — `petri_decide.verify_net`

```text
verify_net(net: Net, *, state_limit: int = 200000) -> VerificationReport
```

Explore tous les marquages atteignables et renvoie le rapport de preuve.

### `WorkflowConfig`

*classe* — `petri_decide.WorkflowConfig`

```text
WorkflowConfig(net: Net, points: tuple[DecisionPoint, ...], executors: Mapping[str, Mapping[str, Any]], humans: Mapping[str, Mapping[str, Any]], base_dir: Path, fingerprint: str, raw: Mapping[str, Any], detectors: Mapping[str, Mapping[str, Any]] = <factory>)
```

Configuration validée, prête à être instanciée par l'`Orchestrator`.

## `petri_decide.audit`

Audit et traçabilité : événements sans données brutes, empreintes, destinations.

Noms propres à ce sous-paquet (les autres sont repris par `petri_decide`).

### `AuditHasher`

*classe* — `petri_decide.audit.AuditHasher`

```text
AuditHasher(key: Secret | None = None)
```

Calcule les empreintes de l'audit : SHA-256 sans clé, HMAC-SHA256 avec clé.

### `DECISION`

*constante* — `petri_decide.audit.DECISION`

Valeur : `'decision'`

### `DEFAULT_AUDIT_KEY_ENV`

*constante* — `petri_decide.audit.DEFAULT_AUDIT_KEY_ENV`

Valeur : `'PETRI_AUDIT_KEY'`

### `EXECUTION_FAILED`

*constante* — `petri_decide.audit.EXECUTION_FAILED`

Valeur : `'execution_failed'`

### `EXECUTION_STARTED`

*constante* — `petri_decide.audit.EXECUTION_STARTED`

Valeur : `'execution_started'`

### `FIRED`

*constante* — `petri_decide.audit.FIRED`

Valeur : `'fired'`

### `HOOK_FAILED`

*constante* — `petri_decide.audit.HOOK_FAILED`

Valeur : `'hook_failed'`

### `HUMAN_REVIEW`

*constante* — `petri_decide.audit.HUMAN_REVIEW`

Valeur : `'human_review'`

### `resolve_audit_key`

*fonction* — `petri_decide.audit.resolve_audit_key`

```text
resolve_audit_key(key: str | Secret | None, key_env: str | None = 'PETRI_AUDIT_KEY') -> Secret | None
```

Clé fournie, sinon variable d'environnement `key_env` si elle est définie, sinon `None`.

### `RUN_FINISHED`

*constante* — `petri_decide.audit.RUN_FINISHED`

Valeur : `'run_finished'`

### `RUN_RESUMED`

*constante* — `petri_decide.audit.RUN_RESUMED`

Valeur : `'run_resumed'`

### `RUN_STARTED`

*constante* — `petri_decide.audit.RUN_STARTED`

Valeur : `'run_started'`

### `sha256_text`

*fonction* — `petri_decide.audit.sha256_text`

```text
sha256_text(text: str) -> str
```

Empreinte `sha256:<hex>` d'un texte.

### `stable_hash`

*fonction* — `petri_decide.audit.stable_hash`

```text
stable_hash(value: Any) -> str
```

Empreinte déterministe d'une valeur (voir le module) ; `TypeError` si impossible.

## `petri_decide.config`

Configuration déclarative : chargement et validation stricte.

Noms propres à ce sous-paquet (les autres sont repris par `petri_decide`).

### `read_config_file`

*fonction* — `petri_decide.config.read_config_file`

```text
read_config_file(path: str | Path) -> dict[str, Any]
```

Lit un fichier JSON ou YAML et renvoie le dictionnaire brut.

## `petri_decide.execution`

Exécutants : contrat, vue immuable de la tâche, issues typées et adaptateurs LLM.

Noms propres à ce sous-paquet (les autres sont repris par `petri_decide`).

### `build_executor`

*fonction* — `petri_decide.execution.build_executor`

```text
build_executor(name: str, spec: Mapping[str, Any], base_dir: Path) -> Executor
```

Instancie l'exécutant `name` décrit par `spec`.

### `CallCounter`

*classe* — `petri_decide.execution.CallCounter`

```text
CallCounter(limit: int)
```

Compte les appels d'un exécutant pendant une transition et applique `max_calls`.

### `EXECUTOR_TYPES`

*constante* — `petri_decide.execution.EXECUTOR_TYPES`

Valeur : `('echo', 'openai', 'pydantic-ai', 'python')`

### `extract_json`

*fonction* — `petri_decide.execution.extract_json`

```text
extract_json(content: str) -> str
```

Isole l'objet JSON d'une réponse (retire les balises `` ``` `` et le texte autour).

### `import_callable`

*fonction* — `petri_decide.execution.import_callable`

```text
import_callable(path: str, base_dir: Path | None = None) -> Callable[..., Any]
```

Importe `"paquet.module:fonction"`.

### `redact`

*fonction* — `petri_decide.execution.redact`

```text
redact(text: str, *secrets: Secret | None) -> str
```

Masque toute occurrence des secrets dans `text`.

### `resolve_secret`

*fonction* — `petri_decide.execution.resolve_secret`

```text
resolve_secret(api_key: str | Secret | None, api_key_env: str | None) -> Secret | None
```

Clé directe, sinon variable d'environnement lue maintenant, sinon `None`.

## `petri_decide.human`

Revue humaine : une politique par relecteur.

Noms propres à ce sous-paquet (les autres sont repris par `petri_decide`).

### `build_policy`

*fonction* — `petri_decide.human.build_policy`

```text
build_policy(name: str, spec: Mapping[str, Any]) -> HumanPolicy
```

Instancie la politique du relecteur `name` décrite par `spec`.

### `DEFAULT_REVIEWER`

*constante* — `petri_decide.human.DEFAULT_REVIEWER`

Valeur : `'default'`

### `HUMAN_TYPES`

*constante* — `petri_decide.human.HUMAN_TYPES`

Valeur : `('approve_all', 'reject_all', 'reject_if_matches', 'interactive')`

## `petri_decide.net`

Réseau de Petri : modèle immuable et sémantique d'un pas d'exécution.

Noms propres à ce sous-paquet (les autres sont repris par `petri_decide`).

### `BudgetPair`

*classe* — `petri_decide.net.BudgetPair`

```text
BudgetPair(pool: str, used: str)
```

Budget conservatif : `pool + used` reste constant (prouvé par `verify`).

### `consume`

*fonction* — `petri_decide.net.consume`

```text
consume(marking: Mapping[str, int], pre: Mapping[str, int]) -> Marking
```

Retire les jetons de `pre`. Lève `ValueError` si un compteur deviendrait négatif.

### `DecisionSite`

*classe* — `petri_decide.net.DecisionSite`

```text
DecisionSite(name: str, source: str, routes: tuple[str, ...], fallback: str, error: str | None = None)
```

Vue minimale d'un point de décision, suffisante pour le moteur et la preuve.

### `Kind`

*classe* — `petri_decide.net.Kind`

```text
Kind(*args, **kwds)
```

Rôle d'une transition, déduit de la configuration.

### `Marking`

*fonction* — `petri_decide.net.Marking`

```text
Marking(*args, **kwargs)
```

dict() -> new empty dictionary dict(mapping) -> new dictionary initialized from a mapping object's (key, value) pairs dict(iterable) -> new dictionary initialized as if via: d = {} for k, v in iterable: d[k] = v dict(**kwargs) -> new dictionary initialized with the name=value pairs in the keyword argument list. For example: dict(one=1, two=2)

### `Net`

*classe* — `petri_decide.net.Net`

```text
Net(*, places: Iterable[str], transitions: Iterable[Transition], initial: Mapping[str, int], terminal: Iterable[str], budgets: Iterable[BudgetPair] = (), sites: Iterable[DecisionSite] = (), max_fires: int = 30, max_calls: int | None = None, parallel: bool = True)
```

Réseau de Petri immuable, partagé par le moteur et le vérificateur.

### `next_step`

*fonction* — `petri_decide.net.next_step`

```text
next_step(net: Net, marking: Mapping[str, int]) -> Step | None
```

Pas suivant pour ce marquage, ou `None` si le run est terminé.

### `produce`

*fonction* — `petri_decide.net.produce`

```text
produce(marking: Mapping[str, int], post: Mapping[str, int]) -> Marking
```

Ajoute les jetons de `post`.

### `route_options`

*fonction* — `petri_decide.net.route_options`

```text
route_options(net: Net, site: DecisionSite, marking: Mapping[str, int]) -> tuple[Transition, ...]
```

Transitions qu'une décision peut effectivement tirer depuis ce marquage.

### `SELECTABLE`

*constante* — `petri_decide.net.SELECTABLE`

Valeur : `{<Kind.APPROVE: 'approve'>, <Kind.EXECUTE: 'execute'>, <Kind.PLAIN: 'plain'>}`

### `Step`

*classe* — `petri_decide.net.Step`

```text
Step(site: DecisionSite | None = None, batch: tuple[Transition, ...] = ())
```

Pas à jouer : soit une décision (`site`), soit un lot de transitions.

### `Transition`

*classe* — `petri_decide.net.Transition`

```text
Transition(name: str, pre: Mapping[str, int], post: Mapping[str, int], kind: Kind = <Kind.PLAIN: 'plain'>, order: int = 0, priority: int = 0, executor: str | None = None, on_failure: str | None = None, outcomes: Mapping[str, str] = <factory>, reviewer: str | None = None, reject: str | None = None, hook: str | None = None, max_calls: int = 0, store: str | None = None)
```

Une transition du réseau.

## `petri_decide.persistence`

Persistance : checkpoints de runs et reprise après crash.

Noms propres à ce sous-paquet (les autres sont repris par `petri_decide`).

### `check_run_id`

*fonction* — `petri_decide.persistence.check_run_id`

```text
check_run_id(run_id: str) -> str
```

Valide un identifiant de run (sûr comme nom de fichier).

### `decode`

*fonction* — `petri_decide.persistence.decode`

```text
decode(value: Any, *, models: Mapping[str, type] | None = None) -> Any
```

Inverse de `encode`.

### `encode`

*fonction* — `petri_decide.persistence.encode`

```text
encode(value: Any, *, models: MutableMapping[str, type] | None = None) -> Any
```

Valeur JSON équivalente à `value` (réversible avec `decode`).

### `model_registry`

*fonction* — `petri_decide.persistence.model_registry`

```text
model_registry(classes: Iterable[Any]) -> dict[str, type]
```

Registre `{"module:Classe": classe}` des classes Pydantic de `classes`.

### `SupportsClaims`

*protocole* — `petri_decide.persistence.SupportsClaims`

Réservation exclusive d'un `run_id` (facultative pour un stockage maison).

### `SupportsPurge`

*protocole* — `petri_decide.persistence.SupportsPurge`

Stockage capable de supprimer les vieux checkpoints (rétention).

## `petri_decide.routing`

Routage : labels, porte de décision, routeurs fournis et calibration.

Noms propres à ce sous-paquet (les autres sont repris par `petri_decide`).

### `adjust_probabilities`

*fonction* — `petri_decide.routing.adjust_probabilities`

```text
adjust_probabilities(probabilities: Mapping[str, float], *, temperature: float = 1.0, bias: Mapping[str, float] | None = None) -> dict[str, float]
```

`p'_i = S * w_i / sum(w)` with `log w_i = (log p_i - b_i) / T` and `S = sum(p)`.

### `build_router`

*fonction* — `petri_decide.routing.build_router`

```text
build_router(point: DecisionPoint, base_dir: Path) -> Router
```

Instancie le routeur décrit par `point.router` (`type` + paramètres).

### `BUILTIN_DETECTORS`

*constante* — `petri_decide.routing.BUILTIN_DETECTORS`

Clés : `pii`

### `clear_shared_models`

*fonction* — `petri_decide.routing.clear_shared_models`

```text
clear_shared_models() -> None
```

Oublie les modèles GLiNER partagés (ils seront rechargés au prochain usage).

### `conformal_quantile`

*fonction* — `petri_decide.routing.conformal_quantile`

```text
conformal_quantile(scores: Sequence[float], alpha: float) -> float
```

Quantile conforme des scores de non-conformité.

### `ConformalReport`

*classe* — `petri_decide.routing.ConformalReport`

```text
ConformalReport(n: int, coverage: float, singleton_rate: float, singleton_accuracy: float, mean_set_size: float)
```

Mesures d'une calibration sur un jeu d'évaluation séparé.

### `Constraint`

*classe* — `petri_decide.routing.Constraint`

```text
Constraint(when: str, forbid: tuple[str, ...], redirect: str | None = None)
```

Si le drapeau `when` est levé, les labels `forbid` ne peuvent pas sortir.

### `detect_pii`

*fonction* — `petri_decide.routing.detect_pii`

```text
detect_pii(text: str) -> bool
```

Vrai si `text` semble contenir une donnée personnelle (voir le module).

### `Detector`

*fonction* — `petri_decide.routing.Detector`

```text
Detector(*args, **kwargs)
```

### `evaluate_gate`

*fonction* — `petri_decide.routing.evaluate_gate`

```text
evaluate_gate(gate: DecisionGate, calibration: ConformalCalibration, samples: Iterable[LabeledSample]) -> ConformalReport
```

Évalue une calibration sur un jeu **séparé** de celui qui a servi à la calibrer.

### `Example`

*classe* — `petri_decide.routing.Example`

```text
Example(text: str, expect: str)
```

Exemple de contrôle : `verify` vérifie que `text` part sur `expect`.

### `FALLBACK`

*constante* — `petri_decide.routing.FALLBACK`

Valeur : `'fallback'`

### `fit_temperature`

*fonction* — `petri_decide.routing.fit_temperature`

```text
fit_temperature(gate: DecisionGate, samples: Iterable[LabeledSample], grid: Sequence[float] = (0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95, 1.0, 1.05, 1.1, 1.15, 1.2, 1.25, 1.3, 1.35, 1.4, 1.45, 1.5, 1.55, 1.6, 1.65, 1.7, 1.75, 1.8, 1.85, 1.9, 1.95, 2.0, 2.05, 2.1, 2.15, 2.2, 2.25, 2.3, 2.35, 2.4, 2.45, 2.5, 2.55, 2.6, 2.65, 2.7, 2.75, 2.8, 2.85, 2.9, 2.95, 3.0)) -> TemperatureFit
```

Temperature that minimizes the negative log-likelihood of the true labels.

### `LabeledSample`

*classe* — `petri_decide.routing.LabeledSample`

```text
LabeledSample(text: str, label: str)
```

Un exemple étiqueté.

### `load_labeled`

*fonction* — `petri_decide.routing.load_labeled`

```text
load_labeled(path: str | Path) -> list[LabeledSample]
```

Lit un fichier JSON Lines `{"text", "label"}`.

### `load_texts`

*fonction* — `petri_decide.routing.load_texts`

```text
load_texts(path: str | Path) -> list[str]
```

Read the `text` of each line of a JSON Lines file (any `label` is ignored).

### `TauRow`

*classe* — `petri_decide.routing.TauRow`

```text
TauRow(tau: float, coverage: float, accuracy: float, fallback_rate: float)
```

Mesures pour un seuil donné.

### `TemperatureFit`

*classe* — `petri_decide.routing.TemperatureFit`

```text
TemperatureFit(temperature: float, nll: float, nll_at_1: float, samples: int)
```

Result of `fit_temperature`.

## `petri_decide.verify`

Vérification formelle : exploration exhaustive et rapport de preuve.

Noms propres à ce sous-paquet (les autres sont repris par `petri_decide`).

### `BUDGET`

*constante* — `petri_decide.verify.BUDGET`

Valeur : `'budget_conservation'`

### `DEADLOCK`

*constante* — `petri_decide.verify.DEADLOCK`

Valeur : `'deadlock'`

### `DEFAULT_STATE_LIMIT`

*constante* — `petri_decide.verify.DEFAULT_STATE_LIMIT`

Valeur : `200000`

### `MAX_CALLS`

*constante* — `petri_decide.verify.MAX_CALLS`

Valeur : `'max_calls'`

### `MAX_FIRES`

*constante* — `petri_decide.verify.MAX_FIRES`

Valeur : `'max_fires'`

### `NON_TERMINATION`

*constante* — `petri_decide.verify.NON_TERMINATION`

Valeur : `'non_termination'`

### `SmokeResult`

*classe* — `petri_decide.verify.SmokeResult`

```text
SmokeResult(point: str, text: str, expected: str, got: str, ok: bool)
```

Résultat d'un exemple de contrôle d'un point de décision.

### `STATE_LIMIT`

*constante* — `petri_decide.verify.STATE_LIMIT`

Valeur : `'state_limit'`

### `STORE_CONFLICT`

*constante* — `petri_decide.verify.STORE_CONFLICT`

Valeur : `'store_conflict'`

### `Violation`

*classe* — `petri_decide.verify.Violation`

```text
Violation(kind: str, message: str, witness: tuple[str, ...] = ())
```

Propriété violée, avec un chemin témoin (transitions tirées depuis l'état initial).
