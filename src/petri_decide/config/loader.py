"""Loading and validation of the declarative configuration.

Accepted formats: Python ``dict``, ``.json`` file, ``.yaml``/``.yml`` file (PyYAML, a
core dependency). Any inconsistency raises :class:`~petri_decide.errors.ConfigError`
**at load time**, with the exact path of the faulty key: a configuration that loads is
structurally consistent (the dynamic proof is done by ``verify``).

Unknown keys are refused: a typo (``on_failur``) never passes silently.

The parsing is split by section (0.6.0, RevueCode m10): :mod:`.reading` (files),
:mod:`.primitives` (elementary validators), :mod:`.net`, :mod:`.points` and
:mod:`.actors`; this module assembles them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

from .._deprecated import LOADER_MOVED, moved
from ..audit.hashing import stable_hash
from ..errors import ConfigError
from ..net.engine import certain_store_conflicts
from ..net.model import Net
from ..routing.point import DecisionPoint
from .actors import _parse_actors
from .guard import check_output_policies, parse_output_guard
from .net import (
    _NET_KEYS,
    _TRANSITION_KEYS,
    _classify,
    _parse_budgets,
    _parse_places,
    _parse_success,
    _parse_terminal,
    _parse_transitions,
)
from .points import _LABEL_KEYS, _POINT_KEYS, _parse_detectors, _parse_points
from .primitives import _bool, _int, _keys, _mapping, _weights
from .profile import DEFAULT_PROFILE, parse_profile
from .reading import read_config_file

__all__ = [
    "WorkflowConfig",
    "load_config",
    "read_config_file",
]

# Section keys, re-exported for the documentation checks (tests/test_doc_snippets.py).
_SECTION_KEYS = (_NET_KEYS, _TRANSITION_KEYS, _POINT_KEYS, _LABEL_KEYS)

_TOP_KEYS = {
    "name",
    "description",
    "version",
    "net",
    "routing",
    "executors",
    "humans",
    "human",
    "detectors",
    "output_guard",
    "profile",
    "strict_exceptions",
}


@dataclass(frozen=True)
class WorkflowConfig:
    """Validated configuration, ready to be instantiated by the ``Orchestrator``."""

    net: Net
    points: tuple[DecisionPoint, ...]
    executors: Mapping[str, Mapping[str, Any]]
    humans: Mapping[str, Mapping[str, Any]]
    base_dir: Path
    fingerprint: str
    raw: Mapping[str, Any]
    detectors: Mapping[str, Mapping[str, Any]] = field(default_factory=lambda: MappingProxyType({}))
    """Declared custom detectors (root key ``detectors``), imported by the orchestrator."""
    output_guard: Mapping[str, Any] | None = None
    """Root key ``output_guard`` (0.7.0): ``{policy, detectors, review_outcome}``."""
    profile: str = DEFAULT_PROFILE
    """Root key ``profile``: ``default`` or ``production-strict`` (ADR 0006)."""
    strict_exceptions: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    """Root key ``strict_exceptions``: ``{check: justification}`` (ADR 0006)."""

    @property
    def executor_names(self) -> frozenset[str]:
        """Executors referenced by the net."""
        return frozenset(
            t.executor for t in self.net.transitions.values() if t.executor is not None
        )

    @property
    def reviewers(self) -> frozenset[str]:
        """Reviewers referenced by the human reviews."""
        return frozenset(
            t.reviewer for t in self.net.transitions.values() if t.reviewer is not None
        )

    @property
    def hooks(self) -> frozenset[str]:
        """Hooks referenced by the transitions."""
        return frozenset(t.hook for t in self.net.transitions.values() if t.hook is not None)


def load_config(
    source: str | Path | Mapping[str, Any], *, base_dir: str | Path | None = None
) -> WorkflowConfig:
    """Load and validate a configuration.

    Args:
        source: path of a ``.json``/``.yaml`` file or an already loaded dictionary.
        base_dir: directory used to resolve relative paths (by default, the file's; the
            current directory for a dictionary).
    """
    raw, directory = _read_source(source, base_dir)
    _keys(raw, _TOP_KEYS, "configuration")
    net_spec = _mapping(raw.get("net"), "net")
    _keys(net_spec, _NET_KEYS, "net")
    places_list = _parse_places(net_spec)
    places = set(places_list)
    initial = _weights(net_spec.get("initial", {}), "net.initial", places, allow_zero=True)
    terminal = _parse_terminal(net_spec, places)
    budgets = _parse_budgets(net_spec, places)

    raws = _parse_transitions(net_spec, places)
    consumed_terminal = sorted({p for raw in raws for p in raw.pre if p in terminal})
    if consumed_terminal:
        raise ConfigError(
            f"net.transitions: a terminal place cannot be consumed {consumed_terminal}"
        )
    points = _parse_points(raw.get("routing"), places, {raw.name for raw in raws}, directory)
    for point in points:
        if point.source in terminal:
            raise ConfigError(f"routing.{point.name}.source: cannot be a terminal place")
    transitions = _classify(raws, points)
    executors, humans = _parse_actors(raw)
    detectors = _parse_detectors(raw.get("detectors", {}), points)

    max_calls = net_spec.get("max_calls")
    net = Net(
        places=places_list,
        transitions=transitions,
        initial=initial,
        terminal=terminal,
        budgets=budgets,
        sites=[point.site() for point in points],
        max_fires=_int(net_spec.get("max_fires", 30), "net.max_fires", 1),
        max_calls=None if max_calls is None else _int(max_calls, "net.max_calls", 0),
        parallel=_bool(net_spec.get("parallel", True), "net.parallel"),
        success=_parse_success(net_spec, terminal, transitions),
    )
    output_guard = parse_output_guard(raw.get("output_guard"))
    check_output_policies(transitions, output_guard)
    profile, strict_exceptions = parse_profile(raw.get("profile"), raw.get("strict_exceptions"))
    conflicts = certain_store_conflicts(net)
    if conflicts:
        raise ConfigError("store_conflict: " + "; ".join(conflicts))
    return WorkflowConfig(
        net=net,
        points=tuple(points),
        executors=MappingProxyType(executors),
        humans=MappingProxyType(humans),
        base_dir=directory,
        fingerprint=_fingerprint(raw, points),
        raw=MappingProxyType(dict(raw)),
        detectors=MappingProxyType(detectors),
        output_guard=output_guard,
        profile=profile,
        strict_exceptions=strict_exceptions,
    )


def _read_source(
    source: str | Path | Mapping[str, Any], base_dir: str | Path | None
) -> tuple[Mapping[str, Any], Path]:
    """Raw mapping and the directory used to resolve relative paths."""
    if isinstance(source, str | Path):
        path = Path(source)
        raw: Mapping[str, Any] = read_config_file(path)
        return raw, Path(base_dir) if base_dir is not None else path.resolve().parent
    raw = _mapping(source, "configuration")
    return raw, Path(base_dir) if base_dir is not None else Path.cwd()


def _fingerprint(raw: Mapping[str, Any], points: list[DecisionPoint]) -> str:
    payload: dict[str, Any] = {
        "config": raw,
        "conformal": {p.name: p.conformal.fingerprint for p in points if p.conformal},
    }
    biased = {p.name: dict(p.bias) for p in points if p.bias}
    if biased:
        # Only when used: fingerprints of configurations without bias are unchanged.
        payload["bias"] = biased
    try:
        return stable_hash(payload)
    except TypeError as exc:
        raise ConfigError(
            f"configuration: {exc}; a configuration only contains JSON/YAML values "
            "(texts, numbers, lists, objects)"
        ) from None


__getattr__ = moved(__name__, LOADER_MOVED)  # 0.5.0 names (RevueCode RC-N4)
