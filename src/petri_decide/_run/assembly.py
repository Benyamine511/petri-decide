"""Construction of the components of an orchestrator from its configuration (internal).

Gates (routers and detectors), executors, review policies, hooks and the egress guard;
plus the ``verify`` warnings on the paths to LLM executors.
"""

from __future__ import annotations

import inspect
import logging
import warnings
from collections.abc import Callable, Iterable, Mapping

from ..config.loader import WorkflowConfig
from ..errors import AutoApprovalWarning, ConfigError
from ..execution.builtin import EchoExecutor, Executor, import_callable
from ..execution.egress import (
    PROTECTIVE_DETECTORS,
    EgressGuard,
    declared_local,
    guard_wanted,
    protective_instance,
    sends_to_llm,
)
from ..execution.factory import build_executor
from ..execution.output_guard import OutputGuard, schema_validator
from ..execution.task import Task
from ..human.policies import DEFAULT_REVIEWER, ApproveAll, HumanPolicy, build_policy
from ..net.model import Net
from ..routing.detectors import BUILTIN_DETECTORS, Detector, detect_pii
from ..routing.factory import build_router
from ..routing.gate import DecisionGate
from ..routing.labels import Router
from ..routing.plugins import build_detector

__all__ = [
    "build_egress_guard",
    "build_executors",
    "build_gates",
    "build_hooks",
    "build_humans",
    "build_output_guard",
    "egress_warnings",
    "executors_reachable",
    "output_guard_warnings",
    "supply_chain_warnings",
]

Hook = Callable[[Task], None]

_LOG = logging.getLogger("petri_decide.orchestrator")


def build_gates(
    config: WorkflowConfig,
    router: Router | Mapping[str, Router] | None,
    detectors: Mapping[str, Detector] | None,
) -> dict[str, DecisionGate]:
    """One gate per point: router given in Python, otherwise the configuration's.

    Detectors: built-in, then declared in the configuration, then given in Python
    (take precedence).
    """
    points = {p.name: p for p in config.points}
    if isinstance(router, Mapping):
        unknown = sorted(set(router) - set(points))
        if unknown:
            raise ConfigError(f"router: unknown decision point(s) {unknown}")
        provided: dict[str, Router] = dict(router)
    elif router is not None:
        provided = dict.fromkeys(points, router)
    else:
        provided = {}
    provided_detectors = dict(detectors or {})
    # Custom detectors declared in the configuration: imported only if they are not
    # provided by the Python API (which takes precedence, as for executors).
    declared = {
        name: build_detector(name, spec, config.base_dir)
        for name, spec in config.detectors.items()
        if name not in provided_detectors
    }
    registry = {**BUILTIN_DETECTORS, **declared, **provided_detectors}
    gates: dict[str, DecisionGate] = {}
    for name, point in points.items():
        chosen = provided.get(name) or build_router(point, config.base_dir)
        if not isinstance(chosen, Router):
            raise ConfigError(f"router of point {name!r}: probabilities() method missing")
        gates[name] = DecisionGate(point, chosen, registry)
    return gates


def build_executors(
    config: WorkflowConfig, executors: Mapping[str, Executor] | None
) -> dict[str, Executor]:
    """Executors of the net: given in Python, otherwise built from the configuration."""
    provided = dict(executors or {})
    needed = config.executor_names
    unused = sorted(set(provided) - needed)
    if unused:
        raise ConfigError(f"executors: executor(s) given but not referenced {unused}")
    built: dict[str, Executor] = {}
    for name in sorted(needed):
        if name in provided:
            if not callable(provided[name]):
                raise ConfigError(f"executors.{name}: a callable is expected")
            built[name] = provided[name]
        elif name in config.executors:
            built[name] = build_executor(name, config.executors[name], config.base_dir)
        else:
            raise ConfigError(f"executors.{name}: referenced by the net but not defined")
        if _is_async(built[name]):
            raise ConfigError(
                f"executors.{name}: an async executor (async def) is not supported: executors "
                "are called synchronously and its coroutine would never run; wrap it, e.g. "
                "lambda task: asyncio.run(fn(task))"
            )
    return built


def _is_async(executor: object) -> bool:
    """``async def`` function, async generator, or object whose ``__call__`` is one (0.8.0)."""
    call = getattr(type(executor), "__call__", None)  # noqa: B004 (the method, not callable())
    return any(
        inspect.iscoroutinefunction(fn) or inspect.isasyncgenfunction(fn) for fn in (executor, call)
    )


def build_humans(
    config: WorkflowConfig, human: HumanPolicy | Mapping[str, HumanPolicy] | None
) -> tuple[dict[str, HumanPolicy], frozenset[str]]:
    """Review policies per reviewer, and the reviewers approved implicitly.

    A named reviewer without policy is refused; only the default reviewer gets an
    implicit automatic approval.
    """
    reviewers = config.reviewers
    if isinstance(human, Mapping):
        unknown = sorted(set(human) - reviewers)
        if unknown:
            raise ConfigError(f"human: unknown reviewer(s) {unknown}")
        provided: dict[str, HumanPolicy] = dict(human)
    elif human is not None:
        provided = dict.fromkeys(reviewers, human)
    else:
        provided = {}
    policies: dict[str, HumanPolicy] = {}
    implicit: set[str] = set()
    for reviewer in sorted(reviewers):
        if reviewer in provided:
            policies[reviewer] = provided[reviewer]
        elif reviewer in config.humans:
            policies[reviewer] = build_policy(reviewer, config.humans[reviewer])
        elif reviewer == DEFAULT_REVIEWER:
            policies[reviewer] = ApproveAll()
            implicit.add(reviewer)
        else:
            # No silent approval for a named reviewer.
            raise ConfigError(f"humans.{reviewer}: missing policy for this reviewer")
    _warn_auto_approval(policies, implicit)
    return policies, frozenset(implicit)


def _warn_auto_approval(humans: Mapping[str, HumanPolicy], implicit: set[str]) -> None:
    """:class:`AutoApprovalWarning` for each automatic reviewer not declared a trial (0.7.0)."""
    for name, policy in sorted(humans.items()):
        if not isinstance(policy, ApproveAll) or policy.trial_only:
            continue
        origin = "no policy configured: implicit approve_all" if name in implicit else "approve_all"
        message = (
            f"reviewer {name!r} approves every review automatically ({origin}): this is "
            f"not a human review. For a trial, declare humans.{name}: "
            "{type: approve_all, trial_only: true}; in production, use interactive, "
            "reject_if_matches or Orchestrator(human=...). The Python API only warns; the "
            "command line (run, resume) refuses it without --allow-approve-all, even "
            "trial_only."
        )
        _LOG.warning(message)
        warnings.warn(message, AutoApprovalWarning, stacklevel=4)


def build_hooks(
    config: WorkflowConfig, hooks: Mapping[str, Hook] | None, builtin: Mapping[str, Hook]
) -> dict[str, Hook]:
    """Hooks of the transitions: given in Python, built-in or ``module:function``."""
    provided = {**builtin, **(hooks or {})}
    resolved: dict[str, Hook] = {}
    for name in sorted(config.hooks):
        if name in provided:
            resolved[name] = provided[name]
        elif ":" in name:
            resolved[name] = import_callable(name, config.base_dir)
        else:
            raise ConfigError(f"unknown hook {name!r} (built-in: {', '.join(builtin)})")
    return resolved


def build_egress_guard(
    gates: Mapping[str, DecisionGate],
    executors: Mapping[str, Executor],
    enabled: bool,
    exempt: Iterable[str],
) -> tuple[EgressGuard, frozenset[str]]:
    """Egress guard (0.6.0): protective detectors and guarded executors.

    Protective detectors: those used by a constraint of their point, plus ``pii`` and the
    built-in model detectors (``gliner-entities``, ``token-pii``) wherever they are
    declared, whatever their name (0.7.0); the built-in ``pii`` detector when
    there is none. Guarded executors: all of them, except those declaring
    ``sends_to_llm = False`` and the explicit exemptions (see :mod:`.execution.egress`).
    """
    exempt = frozenset(exempt) if not isinstance(exempt, str) else frozenset({exempt})
    unknown = sorted(exempt - set(executors))
    if unknown:
        raise ConfigError(f"egress_exempt: unknown executor(s) {unknown}")
    detectors: dict[str, Detector] = {}
    for gate in gates.values():
        protective = {c.when for c in gate.point.constraints} | PROTECTIVE_DETECTORS
        for name, detector in gate.detectors.items():
            if name in protective or protective_instance(detector):
                detectors.setdefault(name, detector)
    guarded = frozenset(
        name
        for name, executor in executors.items()
        if enabled
        and name not in exempt
        and guard_wanted(executor)
        and not declared_local(executor)
    )
    if guarded and not detectors:
        # No protective detector declared (no routing point, or no pii): fail safe.
        detectors[BUILTIN_GUARD] = detect_pii
    return EgressGuard(detectors), guarded


BUILTIN_GUARD = "pii"
"""Detector used by the egress guard when the workflow declares none (second round)."""


def egress_warnings(
    net: Net,
    gates: Mapping[str, DecisionGate],
    executors: Mapping[str, Executor],
    guard: EgressGuard,
    guarded: frozenset[str],
) -> tuple[str, ...]:
    """``verify`` warnings on the paths to LLM executors (0.6.0)."""
    warnings: list[str] = []
    llm = {name for name, e in executors.items() if sends_to_llm(e)}
    for name in sorted(set(executors) - guarded):
        executor = executors[name]
        if isinstance(executor, EchoExecutor):
            continue
        if declared_local(executor):
            warnings.append(
                f"executor {name!r} declares sends_to_llm = False: not checked by the egress "
                "guard; make sure it never sends its input to a model"
            )
        else:
            kind = "LLM executor" if name in llm else "executor"
            warnings.append(
                f"executor {name!r}: {kind} without egress guard "
                "(egress_guard: false, egress_exempt or Orchestrator(egress_guard=False)): "
                "personal data reaching it can be sent to a model"
            )
    if (
        guarded
        and set(guard.detectors) == {BUILTIN_GUARD}
        and not any(BUILTIN_GUARD in gate.detectors for gate in gates.values())
    ):
        warnings.append(
            "egress guard: no protective detector declared (pii, gliner-entities, token-pii or a "
            "detector used by a constraint): the built-in pii detector guards the executors"
        )
    for gate in gates.values():
        warnings.extend(_point_warnings(net, gate, llm))
    return tuple(warnings)


def _point_warnings(net: Net, gate: DecisionGate, llm: set[str]) -> list[str]:
    point = gate.point
    warnings: list[str] = []
    used = {c.when for c in point.constraints}
    for detector in point.detectors:
        if detector not in used:
            warnings.append(
                f"point {point.name!r}: detector {detector!r} raises a flag but no "
                "constraint uses it: flagged inputs are routed like the others "
                "(only the egress guard stops them before an LLM executor)"
            )
    for kind, transition in (("fallback", point.fallback), ("error", point.error)):
        if transition is None:
            continue
        reached = sorted(executors_reachable(net, transition) & llm)
        if reached:
            warnings.append(
                f"point {point.name!r}: the {kind} transition {transition!r} can reach "
                f"the LLM executor(s) {reached} without the label constraints "
                "(only the egress guard protects this path)"
            )
    return warnings


def executors_reachable(net: Net, start: str) -> set[str]:
    """Executors of the transitions reachable after ``start`` (over-approximation)."""
    transitions = net.transitions
    places = set(transitions[start].post)
    seen = {start}
    changed = True
    while changed:
        changed = False
        for transition in transitions.values():
            if transition.name not in seen and places & set(transition.pre):
                seen.add(transition.name)
                places |= set(transition.post)
                changed = True
    return {t.executor for n in seen if (t := transitions[n]).executor is not None}


def supply_chain_warnings(gates: Mapping[str, DecisionGate]) -> tuple[str, ...]:
    """``verify`` warnings for unpinned models (second round of 0.6.0, SecOps E3)."""
    found: dict[str, None] = {}
    for name, gate in gates.items():
        for component in (gate.router, *gate.detectors.values()):
            message = getattr(component, "supply_chain_warning", None)
            if isinstance(message, str):
                found[f"point {name!r}: {message}"] = None
    return tuple(found)


def build_output_guard(
    config: WorkflowConfig,
    gates: Mapping[str, DecisionGate],
    detectors: Mapping[str, Detector] | None,
) -> OutputGuard | None:
    """Output guard (0.7.0): ``None`` when the workflow declares nothing about outputs.

    Detectors: built-in, those of the decision points, declared in the configuration,
    then given in Python (take precedence).
    """
    guard = config.output_guard
    executions = [t for t in config.net.transitions.values() if t.executor is not None]
    if guard is None and not any(t.output_policy or t.output_schema for t in executions):
        return None
    registry: dict[str, Detector] = dict(BUILTIN_DETECTORS)
    for gate in gates.values():
        registry.update(gate.detectors)
    registry.update(detectors or {})
    names = guard["detectors"] if guard else ("pii", "secret")
    for name in names:
        if name not in registry and name in config.detectors:
            registry[name] = build_detector(name, config.detectors[name], config.base_dir)
    unknown = sorted(set(names) - set(registry))
    if unknown:
        raise ConfigError(f"output_guard.detectors: unknown detector(s) {unknown}")
    schemas = {
        t.name: schema_validator(t.output_schema, import_callable(t.output_schema, config.base_dir))
        for t in executions
        if t.output_schema
    }
    return OutputGuard(
        {name: registry[name] for name in names},
        policy=guard["policy"] if guard else "allow",
        review_outcome=guard["review_outcome"] if guard else "review",
        schemas=schemas,
    )


def output_guard_warnings(config: WorkflowConfig) -> tuple[str, ...]:
    """``verify`` warning when the outputs of the executors are not inspected (0.7.0)."""
    if config.output_guard is not None or not config.executor_names:
        return ()
    return (
        "output_guard not declared: executor outputs are kept and passed on without "
        "inspection for personal data or secrets (declare output_guard: {policy: block})",
    )


def length_warnings(gates: Mapping[str, DecisionGate]) -> tuple[str, ...]:
    """``verify`` warnings for GLiNER points that accept long inputs (0.5.0)."""
    found = (gate.point.long_input_warning() for gate in gates.values())
    return tuple(warning for warning in found if warning is not None)


def reviewer_warnings(
    humans: Mapping[str, HumanPolicy], implicit: frozenset[str]
) -> tuple[str, ...]:
    """``verify`` warnings for each reviewer in automatic approval."""
    warnings = []
    for name, policy in sorted(humans.items()):
        if not isinstance(policy, ApproveAll):
            continue
        origin = "default policy, for lack of configuration" if name in implicit else "approve_all"
        warnings.append(
            f"reviewer {name!r}: automatically approves every review ({origin}); "
            "this is not a human review. Configure humans."
            f"{name} (interactive, reject_if_matches...) or Orchestrator(human=...)"
        )
    return tuple(warnings)
