"""Egress guard (0.6.0): the last check before content leaves for an LLM executor.

The decision gate protects **labels**; personal data could still reach a model through
paths the gate never saw: a ``fallback`` or ``error`` transition leading to an LLM, a
second label on the same transition, a hook that rewrites the text after the gate, data
re-injected through the error feedback, the ``field`` option, a tampered checkpoint.

The orchestrator therefore runs the **protective detectors** of the workflow (those
used by a constraint, plus ``pii`` and the built-in model detectors ``gliner-entities`` and
``token-pii`` wherever they are declared, whatever their name) on
the exact user content an LLM executor is about to send. If a flag is raised, nothing is
sent: the execution fails with :class:`~petri_decide.errors.EgressBlocked` and the net
decides what comes next (``on_failure``), as for any failure.

Every executor is guarded (second round of 0.6.0): the built-in ``openai`` and
``pydantic-ai`` ones and **any Python function or object**, which may call a model
itself (the README's ``executors={"llm": analyze}``). Only an executor that declares
``sends_to_llm = False`` (local code; the built-in ``echo``) is left out. The content
checked is ``executor.outgoing_text(view)`` when the executor provides it, otherwise the
request text followed by the summary of the previous failures (what the built-in
executors send), then **always** the failure summary and the task ``data``, ``output``
(previous executor) and ``outputs`` serialized in full (JSON, and every value as
written, numbers included): the guard does not trust what the executor declares
(``sends_to_llm``, an incomplete ``outgoing_text()``) about what it can read (third
round: SecOps R2-2, RevueCode RC2-1, RC2-2). The attributes of Python objects are read
whatever their ``__str__`` shows, and what cannot be read in full blocks with the flag
``uninspectable`` (round 3b: SecOps R3-B, RevueCode R3-N2). A built-in LLM executor
sends only the text and the failure summary, but its call is blocked too when the task
holds personal data elsewhere: fail-safe, opt out with ``egress_guard: false``.

The content checked is bounded (0.8.1, external audit of 0.8.0): beyond
:data:`EGRESS_MAX_CHARS` characters (text, failure summary, ``data``, ``output`` and
``outputs`` serialized), the flag :data:`TOO_LONG` blocks without running the detectors
(fail-closed). The ``max_chars`` of a decision point only bounds the routed text: a large
``data`` used to hold the guard's CPU for as long as the detectors took.

When the workflow declares no protective detector (no routing point, no ``pii``), the
built-in ``pii`` detector guards the executors.

Opt-out, for an executor allowed to read personal data (local model, under contract):
``egress_guard: false`` on the executor in YAML, ``egress_exempt=["name"]`` or
``egress_guard=False`` in Python. ``verify`` reports every executor left unguarded.
"""

from __future__ import annotations

import dataclasses
import datetime
import decimal
import enum
import json
import numbers
import uuid
from collections.abc import Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from pathlib import PurePath
from typing import Any

from ..routing.detectors import Detector
from .feedback import summarize_errors
from .task import TaskView

__all__ = [
    "EGRESS_MAX_CHARS",
    "PROTECTIVE_DETECTORS",
    "TOO_LONG",
    "UNINSPECTABLE",
    "EgressGuard",
    "Uninspectable",
    "declared_local",
    "default_outgoing_text",
    "egress_flags",
    "guard_wanted",
    "outgoing_text",
    "protective_instance",
    "sends_to_llm",
    "serialize_data",
]

PROTECTIVE_DETECTORS = frozenset({"pii", "gliner-entities", "token-pii"})
"""Detector names that protect the egress wherever they are declared, even without
constraint. 0.7.0: an instance of a built-in model detector (``gliner-entities``,
``token-pii``) protects it whatever its name (see :func:`protective_instance`)."""


def protective_instance(detector: object) -> bool:
    """True for a built-in model detector (``gliner-entities``, ``token-pii``).

    Whatever the name it is declared under (0.7.0: ``pii_ner: {type: gliner-entities}``
    without constraint did not guard the egress in 0.6.0).
    """
    from ..routing.entities import GlinerEntitiesDetector
    from ..routing.token_pii import TokenPiiDetector

    return isinstance(detector, GlinerEntitiesDetector | TokenPiiDetector)


def sends_to_llm(executor: object) -> bool:
    """True if ``executor`` sends its input to a language model."""
    return getattr(executor, "sends_to_llm", False) is True


def declared_local(executor: object) -> bool:
    """True if ``executor`` declares that it sends nothing to a model (``sends_to_llm = False``)."""
    return getattr(executor, "sends_to_llm", None) is False


def guard_wanted(executor: object) -> bool:
    """False if the executor was explicitly configured without egress guard."""
    return getattr(executor, "egress_guard", True) is not False


def default_outgoing_text(view: TaskView) -> str:
    """User content the built-in LLM executors send: text, then the failure summary."""
    text = view.text
    if view.errors:
        text += "\n\nPrevious failed attempts:\n" + summarize_errors(view.errors)
    return text


def outgoing_text(executor: object, view: TaskView) -> str:
    """Content checked before ``executor`` runs on ``view`` (see the module).

    The text the executor would send, the summary of the previous failures, then
    ``data``, ``output`` and ``outputs`` serialized in full, whatever the executor
    declares: every executor can read them (third round: SecOps R2-2, RevueCode RC2-1).
    """
    method = getattr(executor, "outgoing_text", None)
    text = method(view) if callable(method) else None
    if not isinstance(text, str):
        text = default_outgoing_text(view)
    elif view.errors:  # the executor's own text: the failure summary is checked too
        text += "\n\n" + summarize_errors(view.errors)
    readable = {
        name: value
        for name, value in (("data", view.data), ("output", view.output), ("outputs", view.outputs))
        if value not in (None, {}, "", [], ())
    }
    if readable:
        text += "\n\n" + serialize_data(readable)
    return text


EGRESS_MAX_CHARS = 200_000
"""Longest content the egress guard inspects (0.8.1): 10 times the default ``max_chars``
of a decision point. The ``pii`` detector reads about 4 µs per character (measured on
2026-12-11, 0.8.1, one CPU core), so at most about one second per detector."""

TOO_LONG = "too_long"
"""Flag of a content longer than :data:`EGRESS_MAX_CHARS` (0.8.1): nothing is sent."""

UNINSPECTABLE = "uninspectable"
"""Flag of a content the guard cannot read in full (round 3b): nothing is sent."""

_MAX_DEPTH = 32
_FAITHFUL = (datetime.date, datetime.time, datetime.timedelta, decimal.Decimal, numbers.Number)
_FAITHFUL_STR = (uuid.UUID, PurePath)


class Uninspectable(ValueError):
    """The guard cannot read a value in full: it blocks rather than guess (fail-closed)."""


def egress_flags(guard: EgressGuard, executor: object, view: TaskView) -> tuple[str, ...]:
    """Flags raised on the content ``executor`` could send; fail-closed (round 3b).

    A content the guard cannot read in full (an object without readable state, an
    iterator, nesting deeper than 32 levels), or a failure while building it (a broken
    ``outgoing_text()``), gives the flag :data:`UNINSPECTABLE` instead of crashing the run
    or letting the content out.
    """
    try:
        text = outgoing_text(executor, view)
    except Exception:  # noqa: BLE001 (fail-closed: what cannot be checked is not sent)
        return (UNINSPECTABLE,)
    return guard(text)


def serialize_data(data: Mapping[str, Any]) -> str:
    """``data`` in full: JSON, then every value as written (``key: value`` lines).

    The JSON form is what an executor would typically send; the written form keeps line
    breaks and quotes that JSON escapes. Objects are serialized with their fields:
    dataclasses, Pydantic models, and any object's attributes (``__dict__``, private ones
    included, and ``__slots__``), whatever its ``__str__`` shows (round 3b). The scalar
    items of a list are also written joined by spaces, so that a value split into items
    is checked whole. A number that can be a French mobile number which lost its
    leading 0 or its ``+`` (nine digits starting with 6 or 7, eleven starting with 336 or
    337) is also written back as one. Raises :class:`Uninspectable` for what cannot be
    read.
    """
    plain = _plain(data, 0, set())
    lines = [f"{path}: {value}" for path, value in _leaves(plain, "")]
    return json.dumps(plain, ensure_ascii=False, default=str) + "\n" + "\n".join(lines)


def _plain(value: Any, depth: int, active: set[int]) -> Any:
    """``value`` as JSON-like builtins (mappings, lists, objects with their fields)."""
    if isinstance(value, (str, int, float, bool, type(None))):
        return value
    if depth > _MAX_DEPTH:
        raise Uninspectable(f"content nested deeper than {_MAX_DEPTH} levels")
    simple = _simple(value)
    if simple is not _NOT_SIMPLE:
        return simple
    if id(value) in active:  # a cycle: this object is already being read
        return "<cycle>"
    active.add(id(value))
    try:
        return _container(value, depth + 1, active)
    finally:
        active.discard(id(value))


_NOT_SIMPLE = object()


def _simple(value: Any) -> Any:
    """Values whose text is faithful, or ``_NOT_SIMPLE``."""
    if isinstance(value, enum.Enum):
        return _plain(value.value, 0, set())
    if isinstance(value, _FAITHFUL):
        return value.isoformat() if hasattr(value, "isoformat") else str(value)
    if isinstance(value, _FAITHFUL_STR):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", errors="replace")
    if type(value) is object:  # a bare sentinel carries nothing
        return "object"
    return _NOT_SIMPLE


def _container(value: Any, depth: int, active: set[int]) -> Any:
    if isinstance(value, Mapping):
        return {_key(k, depth, active): _plain(v, depth, active) for k, v in value.items()}
    if isinstance(value, (Sequence, AbstractSet)):
        return [_plain(v, depth, active) for v in value]
    return _plain(_fields(value), depth, active)


def _key(key: Any, depth: int, active: set[int]) -> str:
    plain = _plain(key, depth, active)
    return plain if isinstance(plain, str) else json.dumps(plain, ensure_ascii=False)


def _fields(value: Any) -> Any:
    """The content of an object: dataclass fields, its dump, or its stored attributes."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: getattr(value, f.name, None) for f in dataclasses.fields(value)}
    for method in ("model_dump", "tolist"):  # Pydantic v2, NumPy
        dump = getattr(value, method, None)
        if callable(dump):
            try:
                return dump()
            except Exception:  # noqa: BLE001 (a broken dump: read the attributes instead)
                break
    return _attributes(value)


def _attributes(value: Any) -> dict[str, Any]:
    """Every attribute stored in ``value`` (``__dict__``, ``__slots__``) and its own text.

    Raises :class:`Uninspectable` for an iterator (reading it would consume it) and for
    an object that stores nothing and has no text of its own.
    """
    if isinstance(value, Iterator):
        raise Uninspectable(f"iterator of type {type(value).__name__}")
    found = dict(_stored(value))
    text = str(value)
    if " object at 0x" not in text:
        found["__str__"] = text
    if not found:
        raise Uninspectable(f"object of type {type(value).__name__} without readable state")
    return found


def _stored(value: Any) -> Iterator[tuple[str, Any]]:
    state = getattr(value, "__dict__", None)
    if isinstance(state, Mapping):
        yield from state.items()
    for cls in type(value).__mro__:
        slots = cls.__dict__.get("__slots__", ())
        for slot in (slots,) if isinstance(slots, str) else slots:
            name = f"_{cls.__name__.lstrip('_')}{slot}" if slot.startswith("__") else slot
            if slot not in ("__dict__", "__weakref__") and hasattr(value, name):
                yield name, getattr(value, name)


def _leaves(value: Any, path: str) -> Iterator[tuple[str, Any]]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _leaves(item, f"{path}.{key}" if path else key)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _leaves(item, f"{path}[{index}]")
        scalars = [str(item) for item in value if isinstance(item, (str, int))]
        if len(scalars) > 1:
            yield f"{path}[*]", " ".join(scalars)
    else:
        yield path, value
        phone = _number_as_phone(value)
        if phone:
            yield f"{path} (number read as a phone number)", phone


def _number_as_phone(value: Any) -> str:
    """A French mobile number stored as a number, written back as one (round 3b).

    ``612345678`` (nine digits, 6 or 7 first) lost its leading 0, ``33612345678`` its
    ``+``; integral floats too. Any other number gives ``""``.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return ""
    if isinstance(value, float) and not value.is_integer():
        return ""
    digits = str(int(value))
    if len(digits) == 9 and digits[0] in "67":
        return "0" + digits
    if len(digits) == 11 and digits[:3] in ("336", "337"):
        return "+" + digits
    return ""


class EgressGuard:
    """Run the protective detectors on an outgoing content; fail-closed.

    Args:
        detectors: ``{name: detector}``; a detector that raises or returns something else
            than ``False`` raises its flag.
        max_chars: longest content inspected; beyond, the flag :data:`TOO_LONG` is raised
            without running the detectors (0.8.1).
    """

    def __init__(
        self, detectors: Mapping[str, Detector], *, max_chars: int = EGRESS_MAX_CHARS
    ) -> None:
        self.detectors = dict(detectors)
        self.max_chars = max_chars

    def __bool__(self) -> bool:
        return bool(self.detectors)

    def __call__(self, text: str) -> tuple[str, ...]:
        """Names of the detectors that object to sending ``text`` (or :data:`TOO_LONG`)."""
        if len(text) > self.max_chars:
            return (TOO_LONG,)
        raised: list[str] = []
        for name, detector in self.detectors.items():
            try:
                result = detector(text)
            except Exception:  # noqa: BLE001 (fail-closed: a failing detector blocks)
                result = True
            if result is not False:
                raised.append(name)
        return tuple(raised)
