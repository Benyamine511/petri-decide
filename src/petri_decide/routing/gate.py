"""Decision gate: turns a router's probabilities into a safe decision.

Pipeline applied to **every** router, in this order:

1. **validation** of the input → ``error`` transition if it is malformed;
2. **detectors** → flags (for example ``pii``);
3. router **contract**: every label present, probabilities in [0, 1], sum ≤ 1;
4. **constraints**: the **union** of the labels forbidden by all the active constraints
   (raised flag) is computed, their probability is set to zero and moved to
   ``redirect`` only if that label is not itself forbidden (otherwise it is removed);
   the order of the constraints therefore cannot reintroduce a forbidden label;
5. **selection** among the labels that are not forbidden: if they are **all** forbidden
   → ``fallback`` (reason ``all_forbidden``, in tau mode as in conformal mode);
   otherwise conformal prediction if a calibration is loaded (forbidden labels removed
   from the predicted set; empty set, ambiguous set or set containing an undercalibrated
   label → ``fallback``), otherwise the ``tau`` threshold (the label's own if it has
   one); below it, or zero probability, → ``fallback``;
6. **final guard**: if the decision still designates a forbidden label, it goes to the
   ``fallback`` (reason ``forbidden_label``).

The router never sees the net and therefore cannot bypass these rules.
"""

from __future__ import annotations

import contextlib
import math
import re
import threading
import weakref
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from ..audit.hashing import stable_hash
from ..errors import ConfigError, ContractViolation, MalformedInput
from .adjust import adjust_probabilities, check_bias, check_temperature
from .detectors import Detector
from .labels import Router, describe_component
from .point import DecisionPoint, routes_automatically

__all__ = [
    "ALL_FORBIDDEN",
    "BELOW_TAU",
    "CONFIDENT",
    "CONFORMAL_AMBIGUOUS",
    "CONFORMAL_EMPTY",
    "CONFORMAL_REDIRECTED",
    "CONFORMAL_SINGLETON",
    "CONFORMAL_UNDERCALIBRATED",
    "FORBIDDEN_LABEL",
    "MALFORMED",
    "NOT_ENABLED",
    "ROUTER_ERROR",
    "Decision",
    "DecisionGate",
    "Reason",
    "router_lock",
]

_ROUTER_LOCKS: weakref.WeakKeyDictionary[object, threading.Lock] = weakref.WeakKeyDictionary()
_STRONG_ROUTER_LOCKS: dict[int, tuple[object, threading.Lock]] = {}
_ROUTER_LOCKS_GUARD = threading.Lock()


def router_lock(router: object) -> AbstractContextManager[Any]:
    """Lock serializing the calls to ``router`` (0.6.0, RevueCode M3).

    ``nullcontext`` for a router declaring ``thread_safe = True``; otherwise **one lock
    per router instance**, shared by every gate using it (in 0.5.0 each gate had its own
    lock, so a router shared by two points could be called by two threads at once).
    """
    if getattr(router, "thread_safe", False) is True:
        return contextlib.nullcontext()
    with _ROUTER_LOCKS_GUARD:
        try:
            return _ROUTER_LOCKS.setdefault(router, threading.Lock())
        except TypeError:  # not weak-referenceable: kept alive with its lock
            kept = _STRONG_ROUTER_LOCKS.setdefault(id(router), (router, threading.Lock()))
            return kept[1]


# Execution knobs and locations, which do not change the probabilities. export_dir and
# device are left out since the second round of 0.6.0 (RevueCode RC-N1): an export copied
# elsewhere, or a model moved from cpu to cuda, keeps its calibration; the export content
# is bound by its fingerprints (runtime, tokenizer and model SHA-256).
# Out of the routing context: execution knobs that do not change the probabilities, and
# the ``sha256:`` pins, whose content is already there through the fingerprints of the
# model, runtime and tokenizer (pinning after a calibration keeps it, RevueCode RC2-3).
_RUNTIME_KNOBS = frozenset({"threads", "serialize", "shared", "export_dir", "device", "sha256"})


def _without_runtime_knobs(described: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in described.items() if k not in _RUNTIME_KNOBS}


def _content_fingerprint(router: object) -> str | None:
    """``router.content_fingerprint()`` (model files, RC-N1) if the router provides it."""
    method = getattr(router, "content_fingerprint", None)
    value = method() if callable(method) else None
    if value is None or isinstance(value, str):
        return value
    raise ConfigError(  # third round of 0.6.0 (Tests T3-1): never accepted as is
        f"router content_fingerprint() must return a str or None, not {type(value).__name__}"
    )


class Reason(StrEnum):
    """Reason of a decision, traced in the audit (0.6.0, RevueCode S1).

    A ``str`` enum: ``Reason.CONFIDENT == "confident"``, so the serialized values (audit,
    checkpoints, ``decision.reason``) are those of 0.5.0. A redirected decision joins two
    reasons with ``+`` (``"conformal_singleton+not_enabled"``): see
    :attr:`Decision.reasons`.

    * ``CONFIDENT``: the best label reaches its ``tau``;
    * ``BELOW_TAU``: below the threshold → fallback;
    * ``CONFORMAL_SINGLETON`` / ``CONFORMAL_AMBIGUOUS`` / ``CONFORMAL_EMPTY``: predicted
      set of one, several or no label;
    * ``CONFORMAL_UNDERCALIBRATED``: the predicted set contains a label without guarantee
      (too few examples, zero threshold) → fallback;
    * ``CONFORMAL_REDIRECTED`` (0.6.0): every label of the predicted set (router
      probabilities, BEFORE the constraints) is forbidden and the constraints redirect
      them to a single allowed label: a deterministic rule **without** conformal guarantee
      (0.5.0 wrongly said ``conformal_singleton``);
    * ``MALFORMED``: invalid input → ``error`` transition;
    * ``NOT_ENABLED``: the chosen transition is not enabled → fallback;
    * ``ALL_FORBIDDEN``: every label is forbidden by the active constraints → fallback
      imposed by a rule (not by uncertainty);
    * ``FORBIDDEN_LABEL``: final guard, the selection designated a forbidden label;
    * ``ROUTER_ERROR``: the router raised or broke its contract during a run → fallback.
    """

    CONFIDENT = "confident"
    BELOW_TAU = "below_tau"
    CONFORMAL_SINGLETON = "conformal_singleton"
    CONFORMAL_AMBIGUOUS = "conformal_ambiguous"
    CONFORMAL_EMPTY = "conformal_empty"
    CONFORMAL_UNDERCALIBRATED = "conformal_undercalibrated"
    CONFORMAL_REDIRECTED = "conformal_redirected"
    MALFORMED = "malformed"
    NOT_ENABLED = "not_enabled"
    ALL_FORBIDDEN = "all_forbidden"
    FORBIDDEN_LABEL = "forbidden_label"
    ROUTER_ERROR = "router_error"

    def __repr__(self) -> str:
        return repr(self.value)  # reads like the 0.5.0 strings: 'confident'


# Module constants kept as aliases of the enum members (0.5.0 names).
CONFIDENT = Reason.CONFIDENT
BELOW_TAU = Reason.BELOW_TAU
CONFORMAL_SINGLETON = Reason.CONFORMAL_SINGLETON
CONFORMAL_AMBIGUOUS = Reason.CONFORMAL_AMBIGUOUS
CONFORMAL_EMPTY = Reason.CONFORMAL_EMPTY
CONFORMAL_UNDERCALIBRATED = Reason.CONFORMAL_UNDERCALIBRATED
CONFORMAL_REDIRECTED = Reason.CONFORMAL_REDIRECTED
MALFORMED = Reason.MALFORMED
NOT_ENABLED = Reason.NOT_ENABLED
ALL_FORBIDDEN = Reason.ALL_FORBIDDEN
FORBIDDEN_LABEL = Reason.FORBIDDEN_LABEL
ROUTER_ERROR = Reason.ROUTER_ERROR

_SUM_TOLERANCE = 1e-6
# C0 and C1 controls (except tab and new lines) and bidi overrides/isolates (0.6.0: the
# C1 controls and bidi characters can disguise a text shown to a human reviewer).
_CONTROL_CHARS = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_RUN_OF_SPACES = re.compile(r"[ \t]{3,}")


@dataclass(frozen=True, kw_only=True)
class Decision:
    """Result of a decision, without the text (only its fingerprint).

    Keyword-only since 0.6.0 (RevueCode S2): ``Decision(point=..., transition=..., ...)``,
    or the factories :meth:`fallback` and :meth:`route`.
    """

    point: str
    transition: str
    label: str | None
    score: float | None
    reason: str
    """A :class:`Reason`, or two joined by ``+`` after a redirection (see :attr:`reasons`)."""
    probabilities: Mapping[str, float]
    flags: tuple[str, ...]
    prediction_set: tuple[str, ...] | None
    content_hash: str

    @classmethod
    def fallback(
        cls,
        point: str,
        transition: str,
        reason: str,
        *,
        score: float | None = None,
        probabilities: Mapping[str, float] | None = None,
        flags: tuple[str, ...] = (),
        prediction_set: tuple[str, ...] | None = None,
        content_hash: str = "",
    ) -> Decision:
        """Decision without label (fallback, error transition...)."""
        return cls(
            point=point,
            transition=transition,
            label=None,
            score=score,
            reason=reason,
            probabilities=dict(probabilities or {}),
            flags=flags,
            prediction_set=prediction_set,
            content_hash=content_hash,
        )

    @classmethod
    def route(
        cls,
        point: str,
        transition: str,
        *,
        label: str,
        score: float,
        reason: str,
        probabilities: Mapping[str, float],
        flags: tuple[str, ...] = (),
        prediction_set: tuple[str, ...] | None = None,
        content_hash: str = "",
    ) -> Decision:
        """Decision routed to ``label``."""
        return cls(
            point=point,
            transition=transition,
            label=label,
            score=score,
            reason=reason,
            probabilities=probabilities,
            flags=flags,
            prediction_set=prediction_set,
            content_hash=content_hash,
        )

    @property
    def reasons(self) -> tuple[Reason, ...]:
        """The reason(s) as :class:`Reason` members, in order (0.6.0)."""
        return tuple(Reason(part) for part in self.reason.split("+"))

    def redirected(self, transition: str, reason: str) -> Decision:
        """Redirected copy (for example to ``fallback`` if the route is not enabled)."""
        return replace(self, transition=transition, reason=f"{self.reason}+{reason}")

    def to_dict(self) -> dict[str, Any]:
        """JSON representation."""
        data = asdict(self)
        data["probabilities"] = dict(self.probabilities)
        data["flags"] = list(self.flags)
        if self.prediction_set is not None:
            data["prediction_set"] = list(self.prediction_set)
        return data


class DecisionGate:
    """Apply the decision pipeline of a :class:`DecisionPoint` with a router.

    Args:
        point: decision point (labels, thresholds, constraints, detectors).
        router: router that provides the probabilities.
        detectors: available detectors ``{name: text -> bool}``; those of the point must
            be among them (otherwise ``ConfigError``).
    """

    def __init__(
        self, point: DecisionPoint, router: Router, detectors: Mapping[str, Detector]
    ) -> None:
        missing = [name for name in point.detectors if name not in detectors]
        if missing:
            raise ConfigError(
                f"routing.{point.name}.detectors: unknown detector(s) {missing}; "
                "built-in: pii. Custom detector: declare it in the root key detectors "
                f"({missing[0]}: {{class: 'module:Class', options: {{...}}}} or "
                "{callable: 'module:function'}), or pass Orchestrator(detectors=...)"
            )
        try:
            check_temperature(point.temperature, f"routing.{point.name}.temperature")
            if point.bias:
                check_bias(point.bias, point.label_names, f"routing.{point.name}.bias")
        except ValueError as exc:
            raise ConfigError(str(exc)) from None
        _check_point(point)
        self.point = point
        self.router = router
        self._detectors = {name: detectors[name] for name in point.detectors}
        calibration = point.conformal
        stale = calibration is not None and calibration.context not in ("", self.routing_context)
        if stale:
            raise ConfigError(
                f"routing.{point.name}.conformal: the calibration was measured in another "
                "routing context (router, labels or descriptions, instruction, "
                "temperature or bias changed): recalibrate (petri-decide calibrate "
                "--conformal)"
            )
        # One lock per router instance (shared by the gates), none if thread-safe (M3).
        self._lock = router_lock(router)

    @property
    def detectors(self) -> Mapping[str, Detector]:
        """Detectors run by this point, by name (read-only view)."""
        return MappingProxyType(self._detectors)

    @property
    def routing_context(self) -> str:
        """Fingerprint of everything that shapes the probabilities a calibration measures.

        The router (its ``describe()`` and its configuration), the labels with their
        descriptions and settings, the instruction, the temperature and the bias. A
        conformal calibration records it (``conformal@2``, 0.6.0) and is refused if it
        changed: the coverage guarantee would no longer hold.
        """
        point = self.point
        # Execution knobs that do not change the probabilities stay out (0.6.0).
        return stable_hash(
            {
                "router": _without_runtime_knobs(describe_component(self.router)),
                "router_content": _content_fingerprint(self.router),
                "router_config": _without_runtime_knobs(dict(point.router)),
                "labels": [
                    {
                        "name": label.name,
                        "description": label.description,
                        "keywords": list(label.keywords),
                    }
                    for label in point.labels
                ],
                "instruction": point.instruction,
                "temperature": point.temperature,
                "bias": {name: point.bias[name] for name in sorted(point.bias)},
            }
        )

    # -- pipeline steps -------------------------------------------------------

    def problem(self, text: object) -> str | None:
        """Reason why the input is malformed, or ``None`` if it is valid."""
        if not isinstance(text, str):
            return "non-text input"
        if not text.strip():
            return "empty input"
        if len(text) > self.point.max_chars:
            return f"input too long (> {self.point.max_chars} characters)"
        if _CONTROL_CHARS.search(text):
            return "control characters"
        if self.point.whitespace_is_corruption and _RUN_OF_SPACES.search(text):
            return "multiple spaces (corrupted input)"
        return None

    def _checked(self, raw: Mapping[str, float]) -> dict[str, float]:
        names = self.point.label_names
        if not isinstance(raw, Mapping):
            raise ContractViolation(f"router of point {self.point.name!r}: a mapping is expected")
        missing = sorted(set(names) - set(raw))
        extra = sorted(set(raw) - set(names))
        if missing or extra:
            raise ContractViolation(
                f"router of point {self.point.name!r}: missing labels {missing}, unknown {extra}"
            )
        checked: dict[str, float] = {}
        for name in names:
            value = raw[name]
            is_number = isinstance(value, int | float) and not isinstance(value, bool)
            if not is_number or not math.isfinite(value) or not 0.0 <= value <= 1.0:
                raise ContractViolation(
                    f"router of point {self.point.name!r}: invalid probability for {name!r}"
                )
            checked[name] = float(value)
        if sum(checked.values()) > 1.0 + _SUM_TOLERANCE:
            raise ContractViolation(f"router of point {self.point.name!r}: sum > 1")
        return checked

    def forbidden(self, flags: Sequence[str]) -> frozenset[str]:
        """Union of the labels forbidden by the active constraints (whose flag is raised)."""
        return frozenset(
            label
            for constraint in self.point.constraints
            if constraint.when in flags
            for label in constraint.forbid
        )

    def router_probabilities(self, text: str) -> dict[str, float]:
        """Router output with its contract checked, **before** bias and temperature.

        This is what :func:`~petri_decide.routing.calibration.fit_label_bias` measures.
        """
        with self._lock:
            raw = self.router.probabilities(text, self.point.labels, self.point.instruction)
        return self._checked(raw)

    def raw_probabilities(self, text: str) -> dict[str, float]:
        """Probabilities of the **router alone**, contract checked, no detector or constraint.

        The optional ``bias`` and ``temperature`` of the point (0.5.0, see
        :mod:`petri_decide.routing.adjust`) are applied; without them the router output
        is returned unchanged.

        This is what calibration measures (:mod:`petri_decide.routing.calibration`): the
        conformal guarantee is about the router ("the true label is in the predicted
        set"); constraints are a deterministic rule applied afterwards, in production, by
        :meth:`decide`. Calibrating after constraints gave a zero probability to the true
        label of flagged examples, hence a skewed threshold (0.4.0).
        """
        checked = self.router_probabilities(text)
        point = self.point
        if point.temperature == 1.0 and not point.bias:
            return checked
        # The adjusted output must still honor the router contract (0.6.0).
        return self._checked(
            adjust_probabilities(checked, temperature=point.temperature, bias=point.bias)
        )

    def flags(self, *texts: str) -> tuple[str, ...]:
        """Flags raised by the detectors of the point on any of ``texts``.

        A detector must return a ``bool`` (0.6.0): any other value (``None`` on an internal
        error, for instance) is a :class:`ContractViolation`, hence a fallback, never a
        silent "no flag".
        """
        raised: list[str] = []
        for name, detector in self._detectors.items():
            for text in texts:
                result = detector(text)
                if not isinstance(result, bool):
                    raise ContractViolation(
                        f"detector {name!r} of point {self.point.name!r}: a bool is expected, "
                        f"got {type(result).__name__}"
                    )
                if result:
                    raised.append(name)
                    break
        return tuple(raised)

    def _flags_fail_closed(self, text: str) -> tuple[str, ...]:
        """Flags of a malformed text: a failing detector counts as raised."""
        raised: list[str] = []
        for name, detector in self._detectors.items():
            try:
                result = detector(text)
            except Exception:  # noqa: BLE001 (fail-closed: an error raises the flag)
                result = True
            if result is not False:
                raised.append(name)
        return tuple(raised)

    def score(self, text: str) -> tuple[dict[str, float], tuple[str, ...]]:
        """Probabilities after contract **and constraints**, and raised flags (production).

        This is not what calibration uses: see :meth:`raw_probabilities`.
        """
        flags = self.flags(text)
        return self._constrained(self.raw_probabilities(text), flags), flags

    def _constrained(self, checked: Mapping[str, float], flags: Sequence[str]) -> dict[str, float]:
        """Apply all the active constraints **together** (independently of their order).

        1. union of the labels forbidden by the active constraints → probability 0;
        2. the **original** mass of each forbidden label is moved only once, to the
           ``redirect`` of the first active constraint that forbids it, and only if that
           ``redirect`` is not itself forbidden; otherwise it is removed (which pushes
           toward the fallback). The sum therefore cannot increase.
        """
        forbidden = self.forbidden(flags)
        probabilities = dict(checked)
        if not forbidden:
            return probabilities
        for label in forbidden:
            probabilities[label] = 0.0
        moved: set[str] = set()
        for constraint in self.point.constraints:
            if constraint.when not in flags:
                continue
            for label in constraint.forbid:
                if label in moved:
                    continue
                moved.add(label)
                target = constraint.redirect
                if target is not None and target not in forbidden:
                    probabilities[target] += checked[label]
        return probabilities

    # -- decision ----------------------------------------------------------------

    def decide(
        self,
        text: object,
        *,
        also_check: Sequence[str] = (),
        content_hash: str | None = None,
    ) -> Decision:
        """Full decision for ``text`` (see the module's pipeline).

        Args:
            text: routed value.
            also_check: other texts the detectors must inspect (0.6.0): with ``field``,
                the request text that the executors will receive. Their flags apply to
                the decision like those of ``text``.
            content_hash: fingerprint of ``text`` computed by the caller (0.6.0: the
                orchestrator passes its HMAC, or ``""`` without audit key); ``None``:
                ``""`` since the second round of 0.6.0 (RevueCode RC-N5; it was the plain
                SHA-256 of the text, which a dictionary of short texts reverses).
        """
        point = self.point
        if content_hash is None:
            content_hash = ""
        elif not isinstance(content_hash, str):
            raise TypeError(f"content_hash: str expected, not {type(content_hash).__name__}")
        problem = self.problem(text)
        if problem is not None:
            if point.error is None:
                raise MalformedInput(f"point {point.name!r}: {problem}")
            # 0.6.0: the detectors run on a malformed text too (fail-closed), so that the
            # flags are traced and the egress guard knows the request carries personal data.
            texts = [t for t in (text, *also_check) if isinstance(t, str)]
            malformed_flags = tuple(
                dict.fromkeys(name for t in texts for name in self._flags_fail_closed(t))
            )
            return Decision(
                point=point.name,
                transition=point.error,
                label=None,
                score=None,
                reason=MALFORMED,
                probabilities={},
                flags=malformed_flags,
                prediction_set=None,
                content_hash=content_hash,
            )

        if not isinstance(text, str):  # pragma: no cover (problem() refuses non-text)
            raise MalformedInput(f"point {point.name!r}: non-text input")
        flags = self.flags(text, *also_check)
        raw = self.raw_probabilities(text)
        probabilities = self._constrained(raw, flags)
        forbidden = self.forbidden(flags)
        return _enforce_forbidden(
            self._select(probabilities, flags, forbidden, content_hash, raw),
            forbidden,
            point.fallback,
        )

    def _redirect_target(
        self, raw_set: Sequence[str], flags: Sequence[str], forbidden: frozenset[str]
    ) -> str | None:
        """Single allowed label the forbidden labels of ``raw_set`` are redirected to.

        Same rule as :meth:`_constrained`: a forbidden label goes to the ``redirect`` of the
        first active constraint that forbids it, if that label is allowed. ``None`` if the
        set is empty, if one of its labels has no allowed target, or if the targets differ.
        """
        targets: set[str] = set()
        for name in raw_set:
            target = next(
                (
                    c.redirect
                    for c in self.point.constraints
                    if c.when in flags and name in c.forbid
                ),
                None,
            )
            if target is None or target in forbidden:
                return None
            targets.add(target)
        return targets.pop() if len(targets) == 1 else None

    def _select(
        self,
        probabilities: dict[str, float],
        flags: tuple[str, ...],
        forbidden: frozenset[str],
        content_hash: str,
        raw: Mapping[str, float] | None = None,
    ) -> Decision:
        """Choice of the route among the labels that are **not forbidden**.

        ``raw``: probabilities before the constraints (conformal mode); by default
        ``probabilities``.
        """
        point = self.point
        raw = probabilities if raw is None else raw
        allowed = tuple(name for name in point.label_names if name not in forbidden)

        if not allowed:
            # Fallback imposed by a rule, not by uncertainty: same reason in tau mode and
            # in conformal mode (in 0.4.0, conformal mode said conformal_empty).
            return Decision(
                point=point.name,
                transition=point.fallback,
                label=None,
                score=max(probabilities.values()),
                reason=ALL_FORBIDDEN,
                probabilities=probabilities,
                flags=flags,
                prediction_set=() if point.conformal is not None else None,
                content_hash=content_hash,
            )

        if point.conformal is not None:
            # On the probabilities the calibration measured (router alone, before the
            # constraints): the redirected mass must not create a singleton (0.6.0).
            raw_set = point.conformal.prediction_set(raw)
            undercalibrated = point.conformal.undercalibrated
            # A forbidden label cannot be a route: it leaves the predicted set.
            predicted = tuple(name for name in raw_set if name not in forbidden)
            if any(name in undercalibrated for name in raw_set):
                # Checked BEFORE removing the forbidden labels: an undercalibrated label
                # (zero threshold, always included) sends to the fallback, as documented.
                reason = CONFORMAL_UNDERCALIBRATED
            elif not predicted:
                target = self._redirect_target(raw_set, flags, forbidden)
                if target is not None:
                    label = point.label(target)
                    return Decision(
                        point=point.name,
                        transition=label.transition,
                        label=label.name,
                        score=probabilities[label.name],
                        reason=CONFORMAL_REDIRECTED,
                        probabilities=probabilities,
                        flags=flags,
                        prediction_set=(),
                        content_hash=content_hash,
                    )
                reason = CONFORMAL_EMPTY
            elif len(predicted) > 1:
                reason = CONFORMAL_AMBIGUOUS
            else:
                label = point.label(predicted[0])
                return Decision(
                    point=point.name,
                    transition=label.transition,
                    label=label.name,
                    score=probabilities[label.name],
                    reason=CONFORMAL_SINGLETON,
                    probabilities=probabilities,
                    flags=flags,
                    prediction_set=predicted,
                    content_hash=content_hash,
                )
            best = max(point.label_names, key=lambda n: probabilities[n])
            return Decision(
                point=point.name,
                transition=point.fallback,
                label=None,
                score=probabilities[best],
                reason=reason,
                probabilities=probabilities,
                flags=flags,
                prediction_set=predicted,
                content_hash=content_hash,
            )

        # max() keeps the first one on a tie: declaration order breaks it.
        best = max(allowed, key=lambda n: probabilities[n])
        label = point.label(best)
        if not routes_automatically(probabilities[best], point.threshold(best)):
            return Decision(
                point=point.name,
                transition=point.fallback,
                label=None,
                score=probabilities[best],
                reason=BELOW_TAU,
                probabilities=probabilities,
                flags=flags,
                prediction_set=None,
                content_hash=content_hash,
            )
        return Decision(
            point=point.name,
            transition=label.transition,
            label=label.name,
            score=probabilities[best],
            reason=CONFIDENT,
            probabilities=probabilities,
            flags=flags,
            prediction_set=None,
            content_hash=content_hash,
        )


def _enforce_forbidden(decision: Decision, forbidden: frozenset[str], fallback: str) -> Decision:
    """Final guard: a decision can never designate a forbidden label."""
    if decision.label is None or decision.label not in forbidden:
        return decision
    return replace(
        decision,
        transition=fallback,
        label=None,
        reason=f"{decision.reason}+{FORBIDDEN_LABEL}",
    )


def _check_point(point: DecisionPoint) -> None:
    """Invariants of a point built in Python (0.6.0; the YAML loader already checks them).

    Constraints name known labels (``forbid``, ``redirect``) and a conformal calibration
    covers exactly the labels of the point. A ``redirect`` to a label forbidden by another
    constraint stays accepted here: the gate removes that mass (see :meth:`_constrained`).
    """
    names = set(point.label_names)
    where = f"routing.{point.name}"
    for i, constraint in enumerate(point.constraints):
        unknown = [label for label in constraint.forbid if label not in names]
        if unknown:
            raise ConfigError(f"{where}.constraints[{i}].forbid: unknown label(s) {unknown!r}")
        if constraint.redirect is not None and constraint.redirect not in names:
            raise ConfigError(
                f"{where}.constraints[{i}].redirect: unknown label {constraint.redirect!r}"
            )
    if point.conformal is not None and set(point.conformal.labels) != names:
        raise ConfigError(f"{where}.conformal: the calibrated labels do not match the point")
