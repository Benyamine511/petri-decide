"""Egress guard (0.6.0): the last check before content leaves for an LLM executor.

The decision gate protects **labels**; personal data could still reach a model through
paths the gate never saw: a ``fallback`` or ``error`` transition leading to an LLM, a
second label on the same transition, a hook that rewrites the text after the gate, data
re-injected through the error feedback, the ``field`` option, a tampered checkpoint.

The orchestrator therefore runs the **protective detectors** of the workflow (those
used by a constraint, plus ``pii`` and ``gliner-entities`` wherever they are declared) on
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
round: SecOps R2-2, RevueCode RC2-1, RC2-2). A built-in LLM executor sends only the text
and the failure summary, but its call is blocked too when the task holds personal data
elsewhere: fail-safe, opt out with ``egress_guard: false``.

When the workflow declares no protective detector (no routing point, no ``pii``), the
built-in ``pii`` detector guards the executors.

Opt-out, for an executor allowed to read personal data (local model, under contract):
``egress_guard: false`` on the executor in YAML, ``egress_exempt=["name"]`` or
``egress_guard=False`` in Python. ``verify`` reports every executor left unguarded.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Iterator, Mapping
from typing import Any

from ..routing.detectors import Detector
from .feedback import summarize_errors
from .task import TaskView

__all__ = [
    "PROTECTIVE_DETECTORS",
    "EgressGuard",
    "declared_local",
    "default_outgoing_text",
    "guard_wanted",
    "outgoing_text",
    "sends_to_llm",
    "serialize_data",
]

PROTECTIVE_DETECTORS = frozenset({"pii", "gliner-entities"})
"""Detectors that protect the egress wherever they are declared, even without constraint."""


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


def serialize_data(data: Mapping[str, Any]) -> str:
    """``data`` in full: JSON, then every value as written (``key: value`` lines).

    The JSON form is what an executor would typically send; the written form keeps line
    breaks and quotes that JSON escapes. Objects (dataclasses,
    Pydantic models...) are serialized with their fields.
    """
    plain = _plain(data)
    lines = [f"{path}: {value}" for path, value in _leaves(plain, "")]
    return json.dumps(plain, ensure_ascii=False, default=str) + "\n" + "\n".join(lines)


def _plain(value: Any, depth: int = 0) -> Any:
    """``value`` as JSON-like builtins (mappings, lists, objects with fields)."""
    if depth > 20 or isinstance(value, (str, int, float, bool, type(None))):
        return value
    if isinstance(value, Mapping):
        return {str(k): _plain(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_plain(v, depth + 1) for v in value]
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        fields = {f.name: getattr(value, f.name, None) for f in dataclasses.fields(value)}
        return _plain(fields, depth + 1)
    dump = getattr(value, "model_dump", None)  # Pydantic v2
    if callable(dump):
        try:
            return _plain(dump(), depth + 1)
        except Exception:  # noqa: BLE001 (a broken model is checked as its text)
            return str(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _leaves(value: Any, path: str) -> Iterator[tuple[str, Any]]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _leaves(item, f"{path}.{key}" if path else key)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _leaves(item, f"{path}[{index}]")
    else:
        yield path, value


class EgressGuard:
    """Run the protective detectors on an outgoing content; fail-closed.

    Args:
        detectors: ``{name: detector}``; a detector that raises or returns something else
            than ``False`` raises its flag.
    """

    def __init__(self, detectors: Mapping[str, Detector]) -> None:
        self.detectors = dict(detectors)

    def __bool__(self) -> bool:
        return bool(self.detectors)

    def __call__(self, text: str) -> tuple[str, ...]:
        """Names of the detectors that object to sending ``text``."""
        raised: list[str] = []
        for name, detector in self.detectors.items():
            try:
                result = detector(text)
            except Exception:  # noqa: BLE001 (fail-closed: a failing detector blocks)
                result = True
            if result is not False:
                raised.append(name)
        return tuple(raised)
