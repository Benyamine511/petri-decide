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

Approve everything (default value, handy for trials).

### `AuditEvent`

*classe* — `petri_decide.AuditEvent`

```text
AuditEvent(run_id: str, seq: int, ts: float, kind: str, input_hash: str, config_hash: str, transition: str | None = None, point: str | None = None, label: str | None = None, score: float | None = None, reason: str | None = None, flags: tuple[str, ...] = (), content_hash: str | None = None, output_hash: str | None = None, error_type: str | None = None, error_hash: str | None = None, latency_ms: float | None = None, calls: int | None = None, final_state: str | None = None, extra: dict[str, Any] = <factory>, prev_hash: str | None = None, hash: str | None = None)
```

An event of a run's trace.

### `AuditSink`

*protocole* — `petri_decide.AuditSink`

Destination of the audit events (file, database, OpenTelemetry...).

### `AuditVerification`

*classe* — `petri_decide.AuditVerification`

```text
AuditVerification(ok: bool, keyed: bool, events: int, runs: Mapping[str, str], errors: tuple[str, ...] = (), warnings: tuple[str, ...] = (), interrupted: Mapping[str, int] = <factory>, file_mode: str = 'inconnu', key_missing: bool = False)
```

Result of `verify_audit`.

### `BudgetExceeded`

*exception* — `petri_decide.BudgetExceeded`

An executor exceeded the number of calls allowed by `max_calls`.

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

Calibrate the conformal thresholds of a point on the **raw** probabilities of its router.

### `CheckpointError`

*exception* — `petri_decide.CheckpointError`

Checkpoint unreadable, incompatible with the configuration or not serializable.

### `CheckpointStore`

*protocole* — `petri_decide.CheckpointStore`

Contrat d'un stockage de checkpoints.

### `ConfigError`

*exception* — `petri_decide.ConfigError`

Invalid configuration. The message gives the path of the faulty key.

### `ConformalCalibration`

*classe* — `petri_decide.ConformalCalibration`

```text
ConformalCalibration(alpha: float, mode: Mode, labels: tuple[str, ...], qhat: Mapping[str, float], counts: Mapping[str, int], point: str = '', warnings: tuple[str, ...] = ())
```

Conformal thresholds of a decision point (JSON-serializable).

### `ContractViolation`

*exception* — `petri_decide.ContractViolation`

A plugged-in component (router, executor) does not respect its contract.

### `ContractViolationError`

*exception* — `petri_decide.ContractViolationError`

Alias of `ContractViolation` (the same class).

### `DbApiAuditSink`

*classe* — `petri_decide.DbApiAuditSink`

```text
DbApiAuditSink(connect: Callable[[], Any], *, table: str = 'petri_decide_audit', paramstyle: str = 'qmark')
```

Write the events to a SQL table through any DB-API 2.0 driver.

### `Decision`

*classe* — `petri_decide.Decision`

```text
Decision(point: str, transition: str, label: str | None, score: float | None, reason: str, probabilities: Mapping[str, float], flags: tuple[str, ...], prediction_set: tuple[str, ...] | None, content_hash: str)
```

Result of a decision, without the text (only its fingerprint).

### `DecisionGate`

*classe* — `petri_decide.DecisionGate`

```text
DecisionGate(point: DecisionPoint, router: Router, detectors: Mapping[str, Detector])
```

Apply the decision pipeline of a `DecisionPoint` with a router.

### `DecisionPoint`

*classe* — `petri_decide.DecisionPoint`

```text
DecisionPoint(name: str, source: str, labels: tuple[LabelSpec, ...], fallback: str, error: str | None = None, field: str | None = None, tau: float = 0.75, instruction: str = '', detectors: tuple[str, ...] = ('pii',), constraints: tuple[Constraint, ...] = (), router: Mapping[str, Any] = <factory>, examples: tuple[Example, ...] = (), whitespace_is_corruption: bool = False, max_chars: int = 20000, conformal: ConformalCalibration | None = None, temperature: float = 1.0, bias: Mapping[str, float] = <factory>)
```

Complete configuration of a decision point.

### `EchoExecutor`

*classe* — `petri_decide.EchoExecutor`

```text
EchoExecutor()
```

Return the request text: for dry runs and tests.

### `evaluate_conformal`

*fonction* — `petri_decide.evaluate_conformal`

```text
evaluate_conformal(calibration: ConformalCalibration, samples: Iterable[tuple[Mapping[str, float], str]]) -> ConformalReport
```

Evaluate a calibration; to do on examples **not** used to calibrate it.

### `example_config`

*fonction* — `petri_decide.example_config`

```text
example_config() -> Path
```

Path of the reference workflow shipped with the package (no key, no model).

### `ExecutionError`

*exception* — `petri_decide.ExecutionError`

Recoverable failure of an executor: the net then fires `on_failure`.

### `Executor`

*protocole* — `petri_decide.Executor`

Contract of an executor.

### `FileCheckpointStore`

*classe* — `petri_decide.FileCheckpointStore`

```text
FileCheckpointStore(directory: str | Path)
```

One JSON file per run, written atomically (temporary file then rename).

### `fit_conformal`

*fonction* — `petri_decide.fit_conformal`

```text
fit_conformal(samples: Iterable[tuple[Mapping[str, float], str]], labels: Sequence[str], *, alpha: float = 0.1, mode: Mode = 'mondrian', point: str = '') -> ConformalCalibration
```

Calibrate the thresholds from `(probabilities, true label)` pairs.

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

GLiNER2 exported to ONNX, without PyTorch (CPU-optimized).

### `GlinerRouter`

*classe* — `petri_decide.GlinerRouter`

```text
GlinerRouter(model: str = 'fastino/GLiNER2.5-multi-Decide', *, device: str = 'cpu', threads: int | None = None, examples: Sequence[tuple[str, str]] = (), shared: bool = True, task: str = 'route', default_instruction: str = '')
```

GLiNER2 through the `gliner2.classification` API (single-label task, softmax).

### `HumanPolicy`

*protocole* — `petri_decide.HumanPolicy`

Contract of a human policy.

### `Interactive`

*classe* — `petri_decide.Interactive`

```text
Interactive(ask: Callable[[str], str] = <built-in function input>, show: Callable[[str], None] = <built-in function print>)
```

Ask for approval in the terminal (`y`, `yes`, `o`, `oui`: approve).

### `JsonlAuditSink`

*classe* — `petri_decide.JsonlAuditSink`

```text
JsonlAuditSink(path: str | Path, *, fsync: bool = True)
```

Append one event per line to a JSON Lines file (thread-safe).

### `KeywordRouter`

*classe* — `petri_decide.KeywordRouter`

```text
KeywordRouter(*, prior: Mapping[str, float] | None = None, weight: float = 3.0, ambiguity: Sequence[str] = (), ambiguity_temperature: float = 2.0)
```

Keyword router (see the module for the formula).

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

A decision label.

### `load`

*fonction* — `petri_decide.load`

```text
load(config: str | Path | dict[str, Any] | WorkflowConfig, **options: Any) -> Orchestrator
```

Load a workflow, **prove** it, and return the orchestrator ready to `run`.

### `load_config`

*fonction* — `petri_decide.load_config`

```text
load_config(source: str | Path | Mapping[str, Any], *, base_dir: str | Path | None = None) -> WorkflowConfig
```

Load and validate a configuration.

### `MalformedInput`

*exception* — `petri_decide.MalformedInput`

Malformed routing input while no `error` transition is declared.

### `MalformedInputError`

*exception* — `petri_decide.MalformedInputError`

Alias of `MalformedInput` (the same class).

### `MemoryAuditSink`

*classe* — `petri_decide.MemoryAuditSink`

```text
MemoryAuditSink()
```

Keep the events in memory (tests, interactive inspection).

### `MemoryCheckpointStore`

*classe* — `petri_decide.MemoryCheckpointStore`

```text
MemoryCheckpointStore(*, clock: Callable[[], float] = <built-in function time>)
```

In-memory checkpoints (tests).

### `normalize_whitespace`

*fonction* — `petri_decide.normalize_whitespace`

```text
normalize_whitespace(task: Task) -> None
```

Provided hook: replaces any run of spaces in the text with a single space.

### `OpenAICompatible`

*classe* — `petri_decide.OpenAICompatible`

```text
OpenAICompatible(model: str, *, base_url: str = 'http://localhost:11434/v1', api_key: str | Secret | None = None, api_key_env: str | None = None, instructions: str | None = None, output_type: type[Any] | None = None, temperature: float | None = 0.0, max_tokens: int | None = None, settings: Mapping[str, Any] | None = None, timeout: float | None = 60.0, json_mode: bool = False, headers: Mapping[str, str] | None = None, opener: Opener | None = None, max_response_bytes: int = 10485760, system: str | None = None, output_model: type[Any] | None = None, extra_body: Mapping[str, Any] | None = None)
```

Call a model through the OpenAI-compatible `chat/completions` API.

### `Orchestrator`

*classe* — `petri_decide.Orchestrator`

```text
Orchestrator(config: str | Path | Mapping[str, Any] | WorkflowConfig, *, router: Router | Mapping[str, Router] | None = None, executors: Mapping[str, Executor] | None = None, human: HumanPolicy | Mapping[str, HumanPolicy] | None = None, detectors: Mapping[str, Detector] | None = None, hooks: Mapping[str, Hook] | None = None, audit: AuditSink | Sequence[AuditSink] = (), checkpoints: CheckpointStore | None = None, checkpoint_models: Iterable[type] = (), keep_finished_data: bool = True, retention: str | float | timedelta | None = None, audit_key: str | Secret | None = None, audit_key_env: str | None = 'PETRI_AUDIT_KEY', require_verified: bool = True, max_workers: int = 8, clock: Callable[[], float] = <built-in function time>)
```

Run a verified workflow.

### `OtelObserver`

*classe* — `petri_decide.OtelObserver`

```text
OtelObserver(tracer: Any = None, *, name: str = 'petri_decide')
```

Audit sink that emits one span per event.

### `Outcome`

*classe* — `petri_decide.Outcome`

```text
Outcome(name: str, output: Any = None)
```

Typed business outcome returned by an executor.

### `PetriDecideError`

*exception* — `petri_decide.PetriDecideError`

Root of all the framework's errors.

### `PydanticAIExecutor`

*classe* — `petri_decide.PydanticAIExecutor`

```text
PydanticAIExecutor(model: Any, *, base_url: str | None = None, api_key: str | Secret | None = None, api_key_env: str | None = None, output_type: Any = None, instructions: str | None = None, tools: Sequence[Any] = (), temperature: float | None = None, max_tokens: int | None = None, timeout: float | None = 60.0, settings: Mapping[str, Any] | None = None, system: str | None = None, output_model: Any = None)
```

Run a `pydantic_ai.Agent` with the guarantees described in the module.

### `PythonExecutor`

*classe* — `petri_decide.PythonExecutor`

```text
PythonExecutor(callable_path: str, base_dir: Path | None = None)
```

Wrap a Python function `(TaskView) -> output` designated by its path.

### `RejectAll`

*classe* — `petri_decide.RejectAll`

```text
RejectAll()
```

Reject everything.

### `RejectIfMatches`

*classe* — `petri_decide.RejectIfMatches`

```text
RejectIfMatches(pattern: str)
```

Reject if the regular expression appears in the text or the last output.

### `Result`

*classe* — `petri_decide.Result`

```text
Result(run_id: str, final_state: str | None, path: tuple[str, ...], output: Any, outputs: Mapping[str, Any], data: Mapping[str, Any], decisions: tuple[Decision, ...], errors: tuple[str, ...], fires: int, calls: int, provenance: Mapping[str, Any], warnings: tuple[str, ...] = ())
```

Result of a run.

### `Router`

*protocole* — `petri_decide.Router`

Contract of a router.

### `RunError`

*exception* — `petri_decide.RunError`

The run cannot continue (failure without `on_failure`, guard reached...).

### `RunLockedError`

*exception* — `petri_decide.RunLockedError`

The run is already being executed (same `run_id`, here or in another process).

### `Secret`

*classe* — `petri_decide.Secret`

```text
Secret(value: str)
```

Secret value whose representation is always masked.

### `sweep_tau`

*fonction* — `petri_decide.sweep_tau`

```text
sweep_tau(gate: DecisionGate, samples: Iterable[LabeledSample], taus: Sequence[float] = (0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95)) -> list[TauRow]
```

Coverage, accuracy and fallback rate for each `tau`, router alone.

### `Task`

*classe* — `petri_decide.Task`

```text
Task(run_id: str, text: str, data: dict[str, Any] = <factory>, output: Any = None, outputs: dict[str, Any] = <factory>, errors: list[str] = <factory>)
```

Mutable state of a run (held by the engine; received by the hooks).

### `TaskView`

*classe* — `petri_decide.TaskView`

```text
TaskView(run_id: str, transition: str, text: str, data: Mapping[str, Any], output: Any, outputs: Mapping[str, Any], errors: tuple[str, ...], max_calls: int, _counter: CallCounter)
```

Read-only view of a run, given to an executor or a human policy.

### `VerificationError`

*exception* — `petri_decide.VerificationError`

The formal proof failed while `require_verified` is on.

### `VerificationReport`

*classe* — `petri_decide.VerificationReport`

```text
VerificationReport(states: int, violations: tuple[Violation, ...], warnings: tuple[str, ...], final_states: tuple[str, ...], max_fires_bound: int | None, max_calls_bound: int | None, smoke: tuple[SmokeResult, ...] = ())
```

Result of the exhaustive exploration of the state space.

### `verify_audit`

*fonction* — `petri_decide.verify_audit`

```text
verify_audit(source: str | Path | Iterable[AuditEvent | Mapping[str, Any]], *, key: str | Secret | None = None, key_env: str | None = 'PETRI_AUDIT_KEY', allow_incomplete: bool = False) -> AuditVerification
```

Verify the integrity of an audit: JSON Lines file or sequence of events.

### `verify_net`

*fonction* — `petri_decide.verify_net`

```text
verify_net(net: Net, *, state_limit: int = 200000) -> VerificationReport
```

Explore every reachable marking and return the proof report.

### `WorkflowConfig`

*classe* — `petri_decide.WorkflowConfig`

```text
WorkflowConfig(net: Net, points: tuple[DecisionPoint, ...], executors: Mapping[str, Mapping[str, Any]], humans: Mapping[str, Mapping[str, Any]], base_dir: Path, fingerprint: str, raw: Mapping[str, Any], detectors: Mapping[str, Mapping[str, Any]] = <factory>)
```

Validated configuration, ready to be instantiated by the `Orchestrator`.

## `petri_decide.audit`

Audit and traceability: events without raw data, fingerprints, sinks.

Noms propres à ce sous-paquet (les autres sont repris par `petri_decide`).

### `AuditHasher`

*classe* — `petri_decide.audit.AuditHasher`

```text
AuditHasher(key: Secret | None = None)
```

Compute the audit fingerprints: SHA-256 without key, HMAC-SHA256 with a key.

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

Given key, otherwise the `key_env` environment variable if set, otherwise `None`.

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

`sha256:<hex>` fingerprint of a text.

### `stable_hash`

*fonction* — `petri_decide.audit.stable_hash`

```text
stable_hash(value: Any) -> str
```

Deterministic fingerprint of a value (see the module); `TypeError` if impossible.

## `petri_decide.config`

Declarative configuration: loading and strict validation.

Noms propres à ce sous-paquet (les autres sont repris par `petri_decide`).

### `read_config_file`

*fonction* — `petri_decide.config.read_config_file`

```text
read_config_file(path: str | Path) -> dict[str, Any]
```

Read a JSON or YAML file and return the raw dictionary.

## `petri_decide.execution`

Executors: contract, immutable task view, typed outcomes and LLM adapters.

Noms propres à ce sous-paquet (les autres sont repris par `petri_decide`).

### `build_executor`

*fonction* — `petri_decide.execution.build_executor`

```text
build_executor(name: str, spec: Mapping[str, Any], base_dir: Path) -> Executor
```

Instantiate the executor `name` described by `spec`.

### `CallCounter`

*classe* — `petri_decide.execution.CallCounter`

```text
CallCounter(limit: int)
```

Count the calls of an executor during a transition and enforce `max_calls`.

### `EXECUTOR_TYPES`

*constante* — `petri_decide.execution.EXECUTOR_TYPES`

Valeur : `('echo', 'openai', 'pydantic-ai', 'python')`

### `extract_json`

*fonction* — `petri_decide.execution.extract_json`

```text
extract_json(content: str) -> str
```

Isolate the JSON object of a response (removes the `` ``` `` fences and surrounding text).

### `import_callable`

*fonction* — `petri_decide.execution.import_callable`

```text
import_callable(path: str, base_dir: Path | None = None) -> Callable[..., Any]
```

Import `"package.module:function"`.

### `redact`

*fonction* — `petri_decide.execution.redact`

```text
redact(text: str, *secrets: Secret | None) -> str
```

Mask every occurrence of the secrets in `text`.

### `resolve_secret`

*fonction* — `petri_decide.execution.resolve_secret`

```text
resolve_secret(api_key: str | Secret | None, api_key_env: str | None) -> Secret | None
```

Direct key, otherwise the environment variable read now, otherwise `None`.

## `petri_decide.human`

Human review: one policy per reviewer.

Noms propres à ce sous-paquet (les autres sont repris par `petri_decide`).

### `build_policy`

*fonction* — `petri_decide.human.build_policy`

```text
build_policy(name: str, spec: Mapping[str, Any]) -> HumanPolicy
```

Instantiate the policy of the reviewer `name` described by `spec`.

### `DEFAULT_REVIEWER`

*constante* — `petri_decide.human.DEFAULT_REVIEWER`

Valeur : `'default'`

### `HUMAN_TYPES`

*constante* — `petri_decide.human.HUMAN_TYPES`

Valeur : `('approve_all', 'reject_all', 'reject_if_matches', 'interactive')`

## `petri_decide.net`

Petri net: immutable model and semantics of one execution step.

Noms propres à ce sous-paquet (les autres sont repris par `petri_decide`).

### `BudgetPair`

*classe* — `petri_decide.net.BudgetPair`

```text
BudgetPair(pool: str, used: str)
```

Conservative budget: `pool + used` stays constant (proven by `verify`).

### `consume`

*fonction* — `petri_decide.net.consume`

```text
consume(marking: Mapping[str, int], pre: Mapping[str, int]) -> Marking
```

Remove the tokens of `pre`. Raises `ValueError` if a counter would go negative.

### `DecisionSite`

*classe* — `petri_decide.net.DecisionSite`

```text
DecisionSite(name: str, source: str, routes: tuple[str, ...], fallback: str, error: str | None = None)
```

Minimal view of a decision point, enough for the engine and the proof.

### `Kind`

*classe* — `petri_decide.net.Kind`

```text
Kind(*args, **kwds)
```

Role of a transition, deduced from the configuration.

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

Immutable Petri net, shared by the engine and the verifier.

### `next_step`

*fonction* — `petri_decide.net.next_step`

```text
next_step(net: Net, marking: Mapping[str, int]) -> Step | None
```

Next step for this marking, or `None` if the run is over.

### `produce`

*fonction* — `petri_decide.net.produce`

```text
produce(marking: Mapping[str, int], post: Mapping[str, int]) -> Marking
```

Add the tokens of `post`.

### `route_options`

*fonction* — `petri_decide.net.route_options`

```text
route_options(net: Net, site: DecisionSite, marking: Mapping[str, int]) -> tuple[Transition, ...]
```

Transitions a decision can actually fire from this marking.

### `SELECTABLE`

*constante* — `petri_decide.net.SELECTABLE`

Valeur : `{<Kind.APPROVE: 'approve'>, <Kind.EXECUTE: 'execute'>, <Kind.PLAIN: 'plain'>}`

### `Step`

*classe* — `petri_decide.net.Step`

```text
Step(site: DecisionSite | None = None, batch: tuple[Transition, ...] = ())
```

Step to play: either a decision (`site`) or a batch of transitions.

### `Transition`

*classe* — `petri_decide.net.Transition`

```text
Transition(name: str, pre: Mapping[str, int], post: Mapping[str, int], kind: Kind = <Kind.PLAIN: 'plain'>, order: int = 0, priority: int = 0, executor: str | None = None, on_failure: str | None = None, outcomes: Mapping[str, str] = <factory>, reviewer: str | None = None, reject: str | None = None, hook: str | None = None, max_calls: int = 0, store: str | None = None)
```

A transition of the net.

## `petri_decide.persistence`

Persistence: run checkpoints and resumption after a crash.

Noms propres à ce sous-paquet (les autres sont repris par `petri_decide`).

### `check_run_id`

*fonction* — `petri_decide.persistence.check_run_id`

```text
check_run_id(run_id: str) -> str
```

Validate a run identifier (safe as a file name).

### `decode`

*fonction* — `petri_decide.persistence.decode`

```text
decode(value: Any, *, models: Mapping[str, type] | None = None) -> Any
```

Inverse of `encode`.

### `encode`

*fonction* — `petri_decide.persistence.encode`

```text
encode(value: Any, *, models: MutableMapping[str, type] | None = None) -> Any
```

JSON value equivalent to `value` (reversible with `decode`).

### `model_registry`

*fonction* — `petri_decide.persistence.model_registry`

```text
model_registry(classes: Iterable[Any]) -> dict[str, type]
```

`{"module:Class": class}` registry of the Pydantic classes of `classes`.

### `SupportsClaims`

*protocole* — `petri_decide.persistence.SupportsClaims`

Exclusive claim of a `run_id` (optional for a custom store).

### `SupportsPurge`

*protocole* — `petri_decide.persistence.SupportsPurge`

Store able to delete old checkpoints (retention).

## `petri_decide.routing`

Routing: labels, decision gate, provided routers and calibration.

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

Instantiate the router described by `point.router` (`type` + parameters).

### `BUILTIN_DETECTORS`

*constante* — `petri_decide.routing.BUILTIN_DETECTORS`

Clés : `pii`

### `clear_shared_models`

*fonction* — `petri_decide.routing.clear_shared_models`

```text
clear_shared_models() -> None
```

Forget the shared GLiNER models (they are reloaded on next use).

### `conformal_quantile`

*fonction* — `petri_decide.routing.conformal_quantile`

```text
conformal_quantile(scores: Sequence[float], alpha: float) -> float
```

Conformal quantile of the nonconformity scores.

### `ConformalReport`

*classe* — `petri_decide.routing.ConformalReport`

```text
ConformalReport(n: int, coverage: float, singleton_rate: float, singleton_accuracy: float, mean_set_size: float)
```

Measurements of a calibration on a separate evaluation set.

### `Constraint`

*classe* — `petri_decide.routing.Constraint`

```text
Constraint(when: str, forbid: tuple[str, ...], redirect: str | None = None)
```

If the `when` flag is raised, the `forbid` labels cannot come out.

### `detect_pii`

*fonction* — `petri_decide.routing.detect_pii`

```text
detect_pii(text: str) -> bool
```

True if `text` seems to contain personal data (see the module).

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

Evaluate a calibration on a set **separate** from the one used to calibrate it.

### `Example`

*classe* — `petri_decide.routing.Example`

```text
Example(text: str, expect: str)
```

Control example: `verify` checks that `text` goes to `expect`.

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

A labeled example.

### `load_labeled`

*fonction* — `petri_decide.routing.load_labeled`

```text
load_labeled(path: str | Path) -> list[LabeledSample]
```

Read a JSON Lines file of `{"text", "label"}`.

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

Measurements for a given threshold.

### `TemperatureFit`

*classe* — `petri_decide.routing.TemperatureFit`

```text
TemperatureFit(temperature: float, nll: float, nll_at_1: float, samples: int)
```

Result of `fit_temperature`.

## `petri_decide.verify`

Formal verification: exhaustive exploration and proof report.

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

Result of a control example of a decision point.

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

Violated property, with a witness path (transitions fired from the initial state).
