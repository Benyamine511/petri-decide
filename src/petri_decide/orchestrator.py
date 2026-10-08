"""Orchestrateur : point d'entrée unique du framework.

.. code-block:: python

    orch = Orchestrator("workflow.yaml", executors={"llm": mon_executant})
    result = orch.run("Compare les offres A et B.")
    result.final_state, result.path, result.output

À la construction, l'orchestrateur instancie routeurs, exécutants et politiques
humaines, vérifie qu'il ne manque rien, puis **prouve** le réseau (désactivable
avec ``require_verified=False``). Un run déroule ensuite les pas définis par
:mod:`petri_decide.net.engine`, en traçant chaque événement et en sauvegardant un
checkpoint après chaque pas si un stockage est fourni.
"""

from __future__ import annotations

import threading
import time
import uuid
import warnings
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any

from ._version import __version__
from .audit.chain import DEFAULT_AUDIT_KEY_ENV, AuditHasher, resolve_audit_key
from .audit.events import (
    DECISION,
    EXECUTION_FAILED,
    EXECUTION_STARTED,
    FIRED,
    HOOK_FAILED,
    HUMAN_REVIEW,
    RUN_FINISHED,
    RUN_RESUMED,
    RUN_STARTED,
    AuditEvent,
    AuditSink,
)
from .config.loader import WorkflowConfig, load_config
from .errors import (
    BudgetExceeded,
    CheckpointError,
    ConfigError,
    ExecutionError,
    MalformedInput,
    RunError,
    RunLockedError,
    VerificationError,
)
from .execution.builtin import Executor, import_callable
from .execution.factory import build_executor
from .execution.secrets import Secret
from .execution.task import Outcome, Task
from .human.policies import DEFAULT_REVIEWER, ApproveAll, HumanPolicy, build_policy
from .net.engine import consume, next_step, produce
from .net.model import DecisionSite, Kind, Marking, Transition
from .persistence.codec import decode, encode, executor_models, model_registry, to_json
from .persistence.store import (
    CheckpointStore,
    SupportsClaims,
    SupportsPurge,
    check_run_id,
    locked_message,
    parse_duration,
)
from .routing.detectors import BUILTIN_DETECTORS, Detector
from .routing.factory import build_router
from .routing.gate import NOT_ENABLED, ROUTER_ERROR, Decision, DecisionGate
from .routing.labels import Router, describe_component
from .routing.plugins import build_detector
from .routing.point import FALLBACK
from .verify.explorer import verify_net
from .verify.report import SmokeResult, VerificationReport

Hook = Callable[[Task], None]

# Runs en cours dans ce processus, par stockage de checkpoints (None : sans stockage).
_ACTIVE_RUNS: set[tuple[int | None, str]] = set()
_ACTIVE_RUNS_LOCK = threading.Lock()
_CHECKPOINT_FORMAT = "petri-decide/checkpoint@1"


def normalize_whitespace(task: Task) -> None:
    """Hook fourni : remplace toute suite d'espaces du texte par un seul espace.

    Args:
        task: tâche du run (son texte est modifié sur place).
    """
    task.text = " ".join(task.text.split())


BUILTIN_HOOKS: dict[str, Hook] = {"normalize_whitespace": normalize_whitespace}


@dataclass(frozen=True)
class Result:
    """Résultat d'un run."""

    run_id: str
    final_state: str | None
    path: tuple[str, ...]
    output: Any
    outputs: Mapping[str, Any]
    data: Mapping[str, Any]
    decisions: tuple[Decision, ...]
    errors: tuple[str, ...]
    fires: int
    calls: int
    provenance: Mapping[str, Any]
    warnings: tuple[str, ...] = ()
    """Points d'attention d'un run terminé (par exemple : dernière exécution en échec)."""

    @property
    def ok(self) -> bool:
        """Vrai si le run a atteint une place terminale."""
        return self.final_state is not None

    def to_dict(self) -> dict[str, Any]:
        """Représentation JSON (sorties non sérialisables converties en texte)."""

        def safe(value: Any) -> Any:
            try:
                return to_json(value)
            except CheckpointError:
                return repr(value)

        return {
            "run_id": self.run_id,
            "final_state": self.final_state,
            "path": list(self.path),
            "output": safe(self.output),
            "outputs": {k: safe(v) for k, v in self.outputs.items()},
            "data": {k: safe(v) for k, v in self.data.items()},
            "decisions": [d.to_dict() for d in self.decisions],
            "errors": list(self.errors),
            "fires": self.fires,
            "calls": self.calls,
            "provenance": dict(self.provenance),
            "warnings": list(self.warnings),
        }


@dataclass
class _RunState:
    """État complet d'un run en cours ; c'est ce qui est sauvegardé en checkpoint."""

    task: Task
    marking: Marking
    input_hash: str
    path: list[str] = field(default_factory=list)
    decisions: list[Decision] = field(default_factory=list)
    fires: int = 0
    calls: int = 0
    seq: int = 0
    seq_reserved: int = 0
    """Plus grand ``seq`` couvert par le dernier checkpoint : jamais réutilisé après reprise."""
    last_hash: str | None = None
    """``hash`` du dernier événement émis (chaînage de l'audit)."""
    finished: bool = False
    final_state: str | None = None
    last_failure: str | None = None
    """Exécutant dont la dernière exécution a échoué sans succès depuis (sinon ``None``)."""

    @property
    def run_id(self) -> str:
        return self.task.run_id


@dataclass(frozen=True)
class _Execution:
    """Issue de l'exécution d'un représentant de lot, avant validation dans le réseau."""

    representative: Transition
    chosen: str
    output: Any = None
    failed: bool = False
    error_type: str | None = None
    error_message: str | None = None
    calls: int = 0
    latency_ms: float = 0.0
    approved: bool | None = None


class Orchestrator:
    """Exécute un workflow vérifié.

    Args:
        config: chemin d'un fichier YAML/JSON, dictionnaire, ou ``WorkflowConfig``.
        router: un routeur pour tous les points, ou ``{point: routeur}`` ;
            par défaut, celui décrit par la configuration.
        executors: ``{nom: exécutant}`` ; remplacent ceux de la configuration.
        human: une politique pour tous les relecteurs, ou ``{relecteur: politique}``.
        detectors: détecteurs supplémentaires ou de remplacement (``{"pii": f}``).
        hooks: hooks ``(Task) -> None`` référencés par la clé ``hook`` des transitions.
        audit: destination(s) d'audit. Une erreur d'audit interrompt le run (*fail-closed*).
            Les événements de chaque run sont toujours chaînés (``prev_hash``, ``hash``) ;
            vérification : ``verify_audit`` ou ``petri-decide audit-verify``.
        audit_key: clé d'audit (HMAC-SHA256 des empreintes et du chaînage). Par défaut, la
            variable d'environnement ``audit_key_env`` si elle est définie, sinon aucune clé
            (chaînage SHA-256 simple). La clé n'est jamais journalisée.
        audit_key_env: variable lue pour la clé d'audit (``PETRI_AUDIT_KEY`` ; ``None`` : aucune).
        checkpoints: stockage de checkpoints pour la reprise après crash.
        keep_finished_data: si ``False``, le checkpoint d'un run **terminé** ne garde ni le
            texte, ni ``data``, ni les sorties, ni les messages d'erreur (seulement le
            chemin, les décisions sans contenu et l'état final) ; ``resume`` d'un tel run
            renvoie un résultat sans ces champs. Défaut ``True`` (comportement 0.3.0).
        retention: rétention automatique des checkpoints de runs **terminés** : ``"30d"``,
            ``"12h"``, un nombre de secondes ou un ``timedelta``. Après chaque run (au plus
            une fois par minute), les checkpoints terminés plus vieux sont supprimés ; un
            run en cours ou interrompu n'est jamais touché. Défaut ``None`` : aucune purge.
        checkpoint_models: classes Pydantic supplémentaires que la reprise peut restaurer
            depuis un checkpoint. Les classes ``output_model`` / ``output_type`` des
            exécutants sont autorisées d'office ; un checkpoint n'importe jamais de code.
        require_verified: refuse de démarrer si la preuve formelle échoue (défaut).
        max_workers: parallélisme maximal d'un lot d'exécutants indépendants.
        clock: horloge (secondes depuis l'époque Unix) qui date les événements d'audit
            (``ts``) ; à remplacer dans les tests.
    """

    def __init__(
        self,
        config: str | Path | Mapping[str, Any] | WorkflowConfig,
        *,
        router: Router | Mapping[str, Router] | None = None,
        executors: Mapping[str, Executor] | None = None,
        human: HumanPolicy | Mapping[str, HumanPolicy] | None = None,
        detectors: Mapping[str, Detector] | None = None,
        hooks: Mapping[str, Hook] | None = None,
        audit: AuditSink | Sequence[AuditSink] = (),
        checkpoints: CheckpointStore | None = None,
        checkpoint_models: Iterable[type] = (),
        keep_finished_data: bool = True,
        retention: str | float | timedelta | None = None,
        audit_key: str | Secret | None = None,
        audit_key_env: str | None = DEFAULT_AUDIT_KEY_ENV,
        require_verified: bool = True,
        max_workers: int = 8,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config if isinstance(config, WorkflowConfig) else load_config(config)
        self.net = self.config.net
        self._clock = clock
        self._max_workers = max(1, max_workers)
        self._audit: tuple[AuditSink, ...] = (
            (audit,) if isinstance(audit, AuditSink) else tuple(audit)
        )
        self._checkpoints = checkpoints
        self._keep_finished_data = keep_finished_data
        self._retention: float | None = None
        if retention is not None:
            try:
                self._retention = parse_duration(retention)
            except ValueError as exc:
                raise ConfigError(f"retention : {exc}") from None
            if not isinstance(checkpoints, SupportsPurge):
                raise ConfigError(
                    "retention demande un stockage de checkpoints qui sait purger "
                    "(checkpoints=FileCheckpointStore(...) ou MemoryCheckpointStore())"
                )
        self._last_purge = float("-inf")
        self._purge_lock = threading.Lock()
        self._hasher = AuditHasher(resolve_audit_key(audit_key, audit_key_env))
        # Taille d'un bloc de seq réservé à chaque checkpoint : au moins tous les
        # événements d'un pas (au plus 4 par transition du lot : début, échec ou revue,
        # tir, échec de hook) plus fin et reprise.
        self._seq_block = 5 * len(self.config.net.transitions) + 4

        self.gates = self._build_gates(router, detectors)
        self.executors = self._build_executors(executors)
        # Classes restaurables depuis un checkpoint : sorties déclarées ou annotées des
        # exécutants (enregistrement automatique), plus checkpoint_models.
        self._models = model_registry(
            [
                *(cls for e in self.executors.values() for cls in executor_models(e)),
                *checkpoint_models,
            ]
        )
        self.humans = self._build_humans(human)
        self.hooks = self._build_hooks(hooks)

        self._report: VerificationReport | None = None
        self.verified = False
        if require_verified:
            report = self.verify(smoke=False)
            if not report.ok:
                raise VerificationError(report)
            self.verified = True

        self.provenance: Mapping[str, Any] = MappingProxyType(
            {
                "petri_decide": __version__,
                "config_hash": self.config.fingerprint,
                "verified": self.verified,
                "audit_chain": self._hasher.algorithm,
                "routers": {name: describe_component(g.router) for name, g in self.gates.items()},
                "conformal": {
                    name: g.point.conformal.fingerprint
                    for name, g in self.gates.items()
                    if g.point.conformal is not None
                },
                "executors": {name: describe_component(e) for name, e in self.executors.items()},
            }
        )

    # -- construction -----------------------------------------------------------

    def _build_gates(
        self, router: Router | Mapping[str, Router] | None, detectors: Mapping[str, Detector] | None
    ) -> dict[str, DecisionGate]:
        """Une porte par point : routeur fourni en Python, sinon celui de la configuration.

        Détecteurs : intégrés, puis déclarés dans la configuration, puis fournis en Python
        (prioritaires).
        """
        points = {p.name: p for p in self.config.points}
        if isinstance(router, Mapping):
            unknown = sorted(set(router) - set(points))
            if unknown:
                raise ConfigError(f"router : point(s) de décision inconnu(s) {unknown}")
            provided: dict[str, Router] = dict(router)
        elif router is not None:
            provided = dict.fromkeys(points, router)
        else:
            provided = {}
        provided_detectors = dict(detectors or {})
        # Détecteurs maison déclarés dans la configuration : importés seulement s'ils ne
        # sont pas fournis par l'API Python (qui a priorité, comme pour les exécutants).
        declared = {
            name: build_detector(name, spec, self.config.base_dir)
            for name, spec in self.config.detectors.items()
            if name not in provided_detectors
        }
        registry = {**BUILTIN_DETECTORS, **declared, **provided_detectors}
        gates: dict[str, DecisionGate] = {}
        for name, point in points.items():
            chosen = provided.get(name) or build_router(point, self.config.base_dir)
            if not isinstance(chosen, Router):
                raise ConfigError(f"router du point {name!r} : méthode probabilities() absente")
            gates[name] = DecisionGate(point, chosen, registry)
        return gates

    def _build_executors(self, executors: Mapping[str, Executor] | None) -> dict[str, Executor]:
        """Exécutants du réseau : fournis en Python, sinon construits depuis la configuration."""
        provided = dict(executors or {})
        needed = self.config.executor_names
        unused = sorted(set(provided) - needed)
        if unused:
            raise ConfigError(f"executors : exécutant(s) fourni(s) mais non référencé(s) {unused}")
        built: dict[str, Executor] = {}
        for name in sorted(needed):
            if name in provided:
                if not callable(provided[name]):
                    raise ConfigError(f"executors.{name} : un appelable est attendu")
                built[name] = provided[name]
            elif name in self.config.executors:
                built[name] = build_executor(
                    name, self.config.executors[name], self.config.base_dir
                )
            else:
                raise ConfigError(f"executors.{name} : référencé par le réseau mais non défini")
        return built

    def _build_humans(
        self, human: HumanPolicy | Mapping[str, HumanPolicy] | None
    ) -> dict[str, HumanPolicy]:
        """Politiques de revue par relecteur ; un relecteur nommé sans politique est refusé."""
        reviewers = self.config.reviewers
        if isinstance(human, Mapping):
            unknown = sorted(set(human) - reviewers)
            if unknown:
                raise ConfigError(f"human : relecteur(s) inconnu(s) {unknown}")
            provided: dict[str, HumanPolicy] = dict(human)
        elif human is not None:
            provided = dict.fromkeys(reviewers, human)
        else:
            provided = {}
        policies: dict[str, HumanPolicy] = {}
        self._implicit_reviewers: set[str] = set()
        for reviewer in sorted(reviewers):
            if reviewer in provided:
                policies[reviewer] = provided[reviewer]
            elif reviewer in self.config.humans:
                policies[reviewer] = build_policy(reviewer, self.config.humans[reviewer])
            elif reviewer == DEFAULT_REVIEWER:
                policies[reviewer] = ApproveAll()
                self._implicit_reviewers.add(reviewer)
            else:
                # Pas d'approbation silencieuse pour un relecteur nommé.
                raise ConfigError(f"humans.{reviewer} : politique manquante pour ce relecteur")
        return policies

    def _build_hooks(self, hooks: Mapping[str, Hook] | None) -> dict[str, Hook]:
        """Hooks des transitions : fournis en Python, intégrés ou ``module:fonction``."""
        provided = {**BUILTIN_HOOKS, **(hooks or {})}
        resolved: dict[str, Hook] = {}
        for name in sorted(self.config.hooks):
            if name in provided:
                resolved[name] = provided[name]
            elif ":" in name:
                resolved[name] = import_callable(name, self.config.base_dir)
            else:
                raise ConfigError(f"hook inconnu {name!r} (intégrés : {', '.join(BUILTIN_HOOKS)})")
        return resolved

    # -- vérification et essai -----------------------------------------------------

    def verify(self, *, smoke: bool = True) -> VerificationReport:
        """Preuve formelle du réseau, plus les exemples de contrôle de chaque point."""
        if self._report is None:
            report = verify_net(self.net)
            extra = self._reviewer_warnings() + self._length_warnings()
            self._report = replace(report, warnings=report.warnings + extra)
        if not smoke:
            return self._report
        results: list[SmokeResult] = []
        for name, gate in self.gates.items():
            for example in gate.point.examples:
                decision = gate.decide(example.text)
                got = decision.label or (
                    FALLBACK if decision.transition == gate.point.fallback else "error"
                )
                results.append(
                    SmokeResult(name, example.text, example.expect, got, got == example.expect)
                )
        return replace(self._report, smoke=tuple(results))

    def _length_warnings(self) -> tuple[str, ...]:
        """``verify`` warnings for GLiNER points that accept long inputs (0.5.0)."""
        found = (gate.point.long_input_warning() for gate in self.gates.values())
        return tuple(warning for warning in found if warning is not None)

    def _reviewer_warnings(self) -> tuple[str, ...]:
        """Avertissements de ``verify`` pour chaque relecteur en approbation automatique."""
        warnings = []
        for name, policy in sorted(self.humans.items()):
            if not isinstance(policy, ApproveAll):
                continue
            origin = (
                "politique par défaut, faute de configuration"
                if name in self._implicit_reviewers
                else "approve_all"
            )
            warnings.append(
                f"relecteur {name!r} : approuve automatiquement toutes les revues ({origin}) ; "
                "ce n'est pas une relecture humaine. Configurez humans."
                f"{name} (interactive, reject_if_matches...) ou Orchestrator(human=...)"
            )
        return tuple(warnings)

    def decide(self, text: str, point: str | None = None) -> Decision:
        """Décision d'un point (le premier par défaut) sans rien exécuter.

        Example:
            >>> import petri_decide
            >>> workflow = petri_decide.load(petri_decide.example_config())
            >>> decision = workflow.decide("Compare les offres A et B")
            >>> decision.label, decision.transition, decision.reason
            ('complexe', 'route_llm', 'confident')
        """
        if not self.gates:
            raise ConfigError("aucun point de décision configuré")
        name = point or next(iter(self.gates))
        if name not in self.gates:
            raise ConfigError(f"point de décision inconnu {name!r}")
        return self.gates[name].decide(text)

    # -- exécution ------------------------------------------------------------------

    def run(
        self, text: str, *, data: Mapping[str, Any] | None = None, run_id: str | None = None
    ) -> Result:
        """Exécute un run complet pour ``text`` (``data`` : données métier optionnelles)."""
        if not isinstance(text, str):
            raise TypeError("text doit être une chaîne")
        run_id = check_run_id(run_id or uuid.uuid4().hex)
        with self._claim(run_id):
            result = self._run(run_id, text, data)
        self._apply_retention()
        return result

    def _apply_retention(self) -> None:
        """Purge des vieux checkpoints terminés (option ``retention``), au plus 1 fois/min."""
        if self._retention is None or not isinstance(self._checkpoints, SupportsPurge):
            return
        with self._purge_lock:
            now = time.monotonic()
            if now - self._last_purge < min(60.0, self._retention):
                return
            self._last_purge = now
        try:
            self._checkpoints.purge(self._retention, finished_only=True)
        except Exception as exc:  # noqa: BLE001 (la rétention ne doit jamais faire échouer un run)
            warnings.warn(
                f"rétention : purge des checkpoints impossible ({type(exc).__name__}: {exc})",
                RuntimeWarning,
                stacklevel=2,
            )

    def _run(self, run_id: str, text: str, data: Mapping[str, Any] | None) -> Result:
        """Démarre un nouveau run : premier checkpoint (réservation), ``run_started``, boucle."""
        if self._checkpoints is not None and self._checkpoints.load(run_id) is not None:
            raise CheckpointError(f"run {run_id!r} déjà enregistré : utilisez resume()")
        state = _RunState(
            task=Task(run_id=run_id, text=text, data=dict(data or {})),
            marking=self.net.initial_marking(),
            input_hash=self._hasher.text(text),
        )
        # Le premier checkpoint (réservation de seq) précède tout événement : si la
        # sauvegarde échoue, rien n'a été émis et le même run_id peut être relancé.
        self._save(state)
        self._emit(state, RUN_STARTED)
        self._save(state)
        return self._loop(state)

    def run_many(
        self,
        items: Iterable[str | Mapping[str, Any]],
        *,
        concurrency: int = 4,
        return_exceptions: bool = False,
    ) -> list[Result | Exception]:
        """Exécute plusieurs runs en parallèle, dans l'ordre des entrées.

        Chaque entrée est un texte ou ``{"text": ..., "data": {...}, "run_id": ...}``.
        Avec ``return_exceptions=True``, une erreur est renvoyée à sa place au lieu d'être levée.
        """

        def one(item: str | Mapping[str, Any]) -> Result | Exception:
            try:
                if isinstance(item, str):
                    return self.run(item)
                return self.run(str(item["text"]), data=item.get("data"), run_id=item.get("run_id"))
            except Exception as exc:
                if return_exceptions:
                    return exc
                raise

        with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
            return list(pool.map(one, list(items)))

    def resume(self, run_id: str, *, force: bool = False) -> Result:
        """Reprend un run interrompu depuis son dernier checkpoint.

        Le pas en cours au moment de l'interruption est rejoué (*au moins une fois*).
        ``force=True`` accepte un checkpoint créé avec une configuration différente.
        """
        if self._checkpoints is None:
            raise CheckpointError("aucun stockage de checkpoints configuré")
        with self._claim(check_run_id(run_id)):
            result = self._resume(run_id, force)
        self._apply_retention()
        return result

    @contextmanager
    def _claim(self, run_id: str) -> Iterator[None]:
        """Réserve ``run_id`` pendant le run.

        Une seconde exécution simultanée échoue (``RunLockedError``) avant tout traitement.
        """
        store = self._checkpoints
        key = (None if store is None else id(store), run_id)
        with _ACTIVE_RUNS_LOCK:
            if key in _ACTIVE_RUNS:
                raise RunLockedError(locked_message(run_id, "dans ce processus"))
            _ACTIVE_RUNS.add(key)
        try:
            claims = store if isinstance(store, SupportsClaims) else None
            if claims is not None:
                claims.claim(run_id)
            try:
                yield
            finally:
                if claims is not None:
                    claims.release(run_id)
        finally:
            with _ACTIVE_RUNS_LOCK:
                _ACTIVE_RUNS.discard(key)

    def _resume(self, run_id: str, force: bool) -> Result:
        """Reprend un run depuis son checkpoint (configuration et clé d'audit contrôlées)."""
        assert self._checkpoints is not None
        saved = self._checkpoints.load(run_id)
        if saved is None:
            raise CheckpointError(f"run inconnu {run_id!r}")
        if saved.get("format") != _CHECKPOINT_FORMAT:
            raise CheckpointError("format de checkpoint inconnu")
        if saved["config_hash"] != self.config.fingerprint and not force:
            raise CheckpointError(
                "la configuration a changé depuis ce checkpoint (force=True pour passer outre)"
            )
        self._check_audit_key(saved)
        state = self._restore(saved)
        if state.finished:
            return self._result(state)
        # Des événements ont pu être émis après ce checkpoint (jusqu'à seq_reserved) :
        # on repart au-delà, et le premier emit sauvegarde une nouvelle réservation.
        state.seq = state.seq_reserved
        self._save(state)  # nouvelle réservation avant d'émettre quoi que ce soit
        self._emit(state, RUN_RESUMED)
        return self._loop(state)

    # -- boucle ------------------------------------------------------------------

    def _loop(self, state: _RunState) -> Result:
        """Joue les pas jusqu'à ce que rien ne soit franchissable, puis clôt le run.

        Un checkpoint est écrit après chaque pas. Un marquage final invalide lève
        :class:`RunError`.
        """
        while True:
            step = next_step(self.net, state.marking)
            if step is None:
                break
            size = len(step.batch) or 1
            if state.fires + size > self.net.max_fires:
                raise RunError(f"max_fires ({self.net.max_fires}) atteint : réseau non vérifié ?")
            if step.site is not None:
                self._decide_step(state, step.site)
            else:
                self._batch_step(state, step.batch)
            self._save(state)

        if not self.net.is_final(state.marking):
            left = {p: n for p, n in state.marking.items() if n and p not in self.net.resources}
            raise RunError(f"run bloqué, jetons restants : {left} (réseau non vérifié ?)")
        state.finished = True
        state.final_state = self.net.final_state(state.marking)
        self._emit(
            state,
            RUN_FINISHED,
            final_state=state.final_state,
            calls=state.calls,
            extra={"last_execution_failed": state.last_failure} if state.last_failure else {},
        )
        self._save(state)
        return self._result(state)

    def _decide_step(self, state: _RunState, site: DecisionSite) -> None:
        """Pas de décision : la porte choisit la route, l'événement ``decision`` est émis.

        Un routeur en panne envoie au repli (raison ``router_error``) ; une entrée malformée
        sans transition ``error`` lève :class:`MalformedInput`.
        """
        gate = self.gates[site.name]
        point = gate.point
        value = state.task.text if point.field is None else state.task.data.get(point.field)
        routed = value if isinstance(value, str) else repr(value)
        failure: Exception | None = None
        try:
            decision = gate.decide(value)
        except MalformedInput:
            raise  # pas de transition error : signalé par verify
        except Exception as exc:  # noqa: BLE001 (routeur en panne ou hors contrat : repli, tracé)
            failure = exc
            decision = Decision(
                point.name, point.fallback, None, None, ROUTER_ERROR, {}, (), None, ""
            )
            state.task.errors.append(f"{point.name}: routeur : {type(exc).__name__}: {exc}")
        if self._hasher.keyed or failure is not None:
            # Empreinte HMAC avec une clé (pas d'attaque par dictionnaire).
            decision = replace(decision, content_hash=self._hasher.text(routed))
        transition = self.net.transitions[decision.transition]
        if not self.net.enabled(state.marking, transition):
            decision = decision.redirected(point.fallback, NOT_ENABLED)
            transition = self.net.transitions[point.fallback]
        state.decisions.append(decision)
        self._emit(
            state,
            DECISION,
            point=point.name,
            transition=transition.name,
            label=decision.label,
            score=decision.score,
            reason=decision.reason,
            flags=decision.flags,
            content_hash=decision.content_hash,
            error_type=None if failure is None else type(failure).__name__,
            error_hash=None if failure is None else self._hasher.text(str(failure)),
        )
        state.marking = consume(state.marking, transition.pre)
        self._commit(state, _Execution(transition, transition.name))

    def _batch_step(self, state: _RunState, batch: tuple[Transition, ...]) -> None:
        """Pas d'exécution : trace, joue le lot, puis applique les issues dans l'ordre.

        Chaque début d'appel est tracé avant l'appel ; un lot de plusieurs exécutants
        indépendants est joué en parallèle.
        """
        for representative in batch:
            state.marking = consume(state.marking, representative.pre)
        budgets = self._allocate_calls(state, batch)
        # « Aucun traitement sans trace » : le début de chaque exécution (exécutant ou
        # relecteur) est tracé AVANT l'appel ; si l'audit échoue, rien n'est exécuté.
        for transition, budget in zip(batch, budgets, strict=True):
            if self._will_call(transition, budget):
                self._emit(
                    state,
                    EXECUTION_STARTED,
                    transition=transition.name,
                    extra={
                        "kind": str(transition.kind),
                        **(
                            {"budget": budget}
                            if transition.kind is Kind.EXECUTE
                            else {"reviewer": transition.reviewer}
                        ),
                    },
                )
        if len(batch) == 1:
            outcomes = [self._play(state, batch[0], budgets[0])]
        else:  # uniquement des exécutants indépendants : exécution parallèle
            with ThreadPoolExecutor(max_workers=min(len(batch), self._max_workers)) as pool:
                outcomes = list(pool.map(lambda t, b: self._play(state, t, b), batch, budgets))
        fatal = next((o for o in outcomes if o.failed and not o.representative.on_failure), None)
        if fatal is not None:
            raise RunError(
                f"{fatal.representative.name} : échec sans on_failure ({fatal.error_type})"
            )
        for outcome in outcomes:
            self._commit(state, outcome)

    @staticmethod
    def _will_call(transition: Transition, budget: int) -> bool:
        """Vrai si jouer la transition appelle du code externe (exécutant, relecteur)."""
        if transition.kind is Kind.APPROVE:
            return True
        return transition.kind is Kind.EXECUTE and not (budget == 0 and transition.max_calls > 0)

    def _allocate_calls(self, state: _RunState, batch: tuple[Transition, ...]) -> list[int]:
        """Budget d'appels de chaque exécution du lot.

        ``max_calls`` de la transition, dans la limite de ce qui reste de
        ``net.max_calls`` (dans l'ordre du lot).
        """
        remaining = None if self.net.max_calls is None else self.net.max_calls - state.calls
        budgets: list[int] = []
        for transition in batch:
            budget = transition.max_calls if transition.kind is Kind.EXECUTE else 0
            if remaining is not None:
                budget = max(0, min(budget, remaining))
                remaining -= budget
            budgets.append(budget)
        return budgets

    def _play(self, state: _RunState, transition: Transition, budget: int) -> _Execution:
        """Joue un représentant de lot ; ne modifie pas l'état (exécutable en parallèle)."""
        if transition.kind is Kind.APPROVE:
            view, _ = state.task.view(transition.name, 0)
            assert transition.reviewer is not None
            assert transition.reject is not None
            approved = bool(self.humans[transition.reviewer](view))
            return _Execution(
                transition, transition.name if approved else transition.reject, approved=approved
            )
        if transition.kind is not Kind.EXECUTE:
            return _Execution(transition, transition.name)

        assert transition.executor is not None
        if budget == 0 and transition.max_calls > 0:  # budget du run épuisé : on n'appelle pas
            return _Execution(
                transition,
                transition.on_failure or transition.name,
                failed=True,
                error_type=BudgetExceeded.__name__,
                error_message=(
                    f"budget d'appels du run épuisé (net.max_calls = {self.net.max_calls}) : "
                    "exécutant non appelé"
                ),
            )
        executor = self.executors[transition.executor]
        view, counter = state.task.view(transition.name, budget)
        started = time.perf_counter()
        try:
            output = executor(view)
            if isinstance(output, Outcome):
                if output.name not in transition.outcomes:
                    raise ExecutionError(f"issue {output.name!r} non déclarée dans outcomes")
                chosen, output = transition.outcomes[output.name], output.output
            else:
                chosen = transition.name
            return _Execution(
                transition,
                chosen,
                output=output,
                calls=counter.used,
                latency_ms=(time.perf_counter() - started) * 1000,
            )
        except Exception as exc:  # noqa: BLE001 (le réseau décide de la suite via on_failure)
            return _Execution(
                transition,
                transition.on_failure or transition.name,
                failed=True,
                error_type=type(exc).__name__,
                error_message=str(exc),
                calls=counter.used,
                latency_ms=(time.perf_counter() - started) * 1000,
            )

    def _commit(self, state: _RunState, outcome: _Execution) -> None:
        """Applique une issue au réseau et à la tâche, trace, puis lance le hook."""
        chosen = self.net.transitions[outcome.chosen]
        representative = outcome.representative
        state.marking = produce(state.marking, chosen.post)
        state.path.append(chosen.name)
        state.fires += 1
        state.calls += outcome.calls
        task = state.task
        if outcome.failed:
            state.last_failure = representative.name
            task.errors.append(
                f"{representative.name}: {outcome.error_type}: {outcome.error_message}"
            )
            self._emit(
                state,
                EXECUTION_FAILED,
                transition=representative.name,
                error_type=outcome.error_type,
                error_hash=self._hasher.text(outcome.error_message or ""),
                calls=outcome.calls,
                latency_ms=outcome.latency_ms,
            )
        elif representative.kind is Kind.EXECUTE:
            state.last_failure = None
            task.output = outcome.output
            task.outputs[representative.name] = outcome.output
            if representative.store:
                task.data[representative.store] = outcome.output
        if outcome.approved is not None:
            self._emit(
                state,
                HUMAN_REVIEW,
                transition=representative.name,
                reason="approved" if outcome.approved else "rejected",
                extra={"reviewer": representative.reviewer},
            )
        output_hash = None
        unhashable: dict[str, Any] = {}
        if representative.kind is Kind.EXECUTE and not outcome.failed:
            try:
                output_hash = self._hasher.value(outcome.output)
            except TypeError:  # sortie sans forme canonique : signalée, pas de faux hash
                unhashable = {"output_unhashable": type(outcome.output).__name__}
        self._emit(
            state,
            FIRED,
            transition=chosen.name,
            output_hash=output_hash,
            calls=outcome.calls if representative.kind is Kind.EXECUTE else None,
            latency_ms=outcome.latency_ms if representative.kind is Kind.EXECUTE else None,
            extra={
                "kind": str(chosen.kind),
                **({"from": representative.name} if chosen is not representative else {}),
                **unhashable,
            },
        )
        if self.net.max_calls is not None and state.calls > self.net.max_calls:
            # Un exécutant a fait plus d'appels que son budget (compte après coup) : on
            # arrête le run avant tout nouvel appel.
            raise RunError(
                f"net.max_calls ({self.net.max_calls}) dépassé : {state.calls} appels "
                f"(dont {outcome.calls} par {representative.name}, au-delà de son budget)"
            )
        if chosen.hook:
            try:
                self.hooks[chosen.hook](task)
            except Exception as exc:  # noqa: BLE001 (hook : le run continue, l'échec est tracé)
                task.errors.append(
                    f"{chosen.name}: hook {chosen.hook} : {type(exc).__name__}: {exc}"
                )
                self._emit(
                    state,
                    HOOK_FAILED,
                    transition=chosen.name,
                    error_type=type(exc).__name__,
                    error_hash=self._hasher.text(str(exc)),
                    extra={"hook": chosen.hook},
                )

    # -- audit, checkpoints, résultat ------------------------------------------------

    def _emit(self, state: _RunState, kind: str, **fields: Any) -> None:
        """Scelle un événement d'audit (chaînage, HMAC éventuel) et l'envoie aux destinations."""
        if self._checkpoints is not None and state.seq >= state.seq_reserved:
            # Impossible par construction : chaque checkpoint réserve un bloc couvrant un pas.
            raise RunError("réserve de numéros d'audit épuisée")  # pragma: no cover
        state.seq += 1
        event = self._hasher.seal(
            AuditEvent(
                run_id=state.run_id,
                seq=state.seq,
                ts=self._clock(),
                kind=kind,
                input_hash=state.input_hash,
                config_hash=self.config.fingerprint,
                **fields,
                prev_hash=state.last_hash,
            )
        )
        state.last_hash = event.hash
        for sink in self._audit:
            sink.emit(event)

    def _save(self, state: _RunState) -> None:
        """Écrit le checkpoint du run (rien sans stockage) et réserve un bloc de ``seq``."""
        if self._checkpoints is None:
            return
        # Chaque checkpoint réserve un bloc de seq couvrant au moins un pas complet.
        state.seq_reserved = max(state.seq_reserved, state.seq + self._seq_block)
        task = state.task
        redact = state.finished and not self._keep_finished_data
        if redact:  # données brutes non conservées une fois le run terminé
            task = Task(run_id=task.run_id, text="")
        self._checkpoints.save(
            state.run_id,
            {
                "format": _CHECKPOINT_FORMAT,
                "petri_decide": __version__,
                "config_hash": self.config.fingerprint,
                "run_id": state.run_id,
                "marking": dict(state.marking),
                "text": task.text,
                "data": encode(task.data, models=self._models),
                "output": encode(task.output, models=self._models),
                "outputs": encode(task.outputs, models=self._models),
                "errors": list(task.errors),
                "path": list(state.path),
                "decisions": [d.to_dict() for d in state.decisions],
                "fires": state.fires,
                "calls": state.calls,
                "seq": state.seq,
                "seq_reserved": max(state.seq_reserved, state.seq),
                "last_hash": state.last_hash,
                "audit_chain": self._hasher.algorithm,
                "audit_key_id": self._hasher.key_id,
                "input_hash": state.input_hash,
                "finished": state.finished,
                "final_state": state.final_state,
                "last_failure": state.last_failure,
                **({"redacted": True} if redact else {}),
            },
        )

    def _check_audit_key(self, saved: Mapping[str, Any]) -> None:
        """Refuse de prolonger une chaîne d'audit avec une autre clé (invérifiable ensuite)."""
        if "audit_chain" not in saved:  # checkpoint 0.3.0 : pas de chaînage à prolonger
            return
        before, now = saved.get("audit_key_id"), self._hasher.key_id
        if before == now:
            return
        if now is None:
            hint = (
                "ce run a été démarré avec une clé d'audit, mais aucune n'est configurée : "
                f"définissez la même clé ({DEFAULT_AUDIT_KEY_ENV} ou audit_key=) avant de reprendre"
            )
        elif before is None:
            hint = (
                "ce run a été démarré sans clé d'audit : reprenez-le sans clé "
                f"({DEFAULT_AUDIT_KEY_ENV} non définie, ou audit_key_env=None)"
            )
        else:
            hint = "ce run a été démarré avec une autre clé d'audit : reprenez-le avec la même clé"
        raise CheckpointError(hint)

    def _restore(self, saved: Mapping[str, Any]) -> _RunState:
        """Reconstruit l'état d'un run depuis un checkpoint (``CheckpointError`` si incomplet)."""
        try:
            decisions = [
                Decision(
                    point=d["point"],
                    transition=d["transition"],
                    label=d["label"],
                    score=d["score"],
                    reason=d["reason"],
                    probabilities=dict(d["probabilities"]),
                    flags=tuple(d["flags"]),
                    prediction_set=tuple(d["prediction_set"])
                    if d.get("prediction_set") is not None
                    else None,
                    content_hash=d["content_hash"],
                )
                for d in saved["decisions"]
            ]
            marking = {p: int(saved["marking"].get(p, 0)) for p in self.net.places}
            task = Task(
                run_id=str(saved["run_id"]),
                text=str(saved["text"]),
                data=dict(decode(saved["data"], models=self._models)),
                output=decode(saved["output"], models=self._models),
                outputs=dict(decode(saved["outputs"], models=self._models)),
                errors=[str(e) for e in saved["errors"]],
            )
            return _RunState(
                task=task,
                marking=marking,
                input_hash=str(saved["input_hash"]),
                path=[str(p) for p in saved["path"]],
                decisions=decisions,
                fires=int(saved["fires"]),
                calls=int(saved["calls"]),
                seq=int(saved["seq"]),
                # Checkpoint 0.3.0 (sans réservation) : au plus un pas d'événements a pu
                # être émis après la sauvegarde ; on saute d'un bloc pour ne rien réutiliser.
                seq_reserved=int(saved.get("seq_reserved", int(saved["seq"]) + self._seq_block)),
                last_hash=saved.get("last_hash"),
                finished=bool(saved["finished"]),
                final_state=saved.get("final_state"),
                last_failure=saved.get("last_failure"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise CheckpointError(f"checkpoint incomplet ({type(exc).__name__}: {exc})") from None

    def _result(self, state: _RunState) -> Result:
        """Résultat public (:class:`Result`) d'un état de run."""
        task = state.task
        return Result(
            run_id=state.run_id,
            final_state=state.final_state,
            path=tuple(state.path),
            output=task.output,
            outputs=MappingProxyType(dict(task.outputs)),
            data=MappingProxyType(dict(task.data)),
            decisions=tuple(state.decisions),
            errors=tuple(task.errors),
            fires=state.fires,
            calls=state.calls,
            provenance=self.provenance,
            warnings=self._run_warnings(state),
        )

    @staticmethod
    def _run_warnings(state: _RunState) -> tuple[str, ...]:
        """Avertissement d'abandon après échec, si la dernière exécution a échoué."""
        if not (state.finished and state.last_failure):
            return ()
        return (
            f"run terminé dans {state.final_state!r} alors que la dernière exécution de "
            f"{state.last_failure} a échoué (abandon après échec) : aucune sortie ne la "
            "remplace, vérifiez result.errors",
        )
