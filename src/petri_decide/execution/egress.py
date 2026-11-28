"""Egress guard (0.5.1): the last check before content leaves for an LLM executor.

The decision gate protects **labels**; personal data could still reach a model through
paths the gate never saw: a ``fallback`` or ``error`` transition leading to an LLM, a
second label on the same transition, a hook that rewrites the text after the gate, data
re-injected through the error feedback, the ``field`` option, a tampered checkpoint.

The orchestrator therefore runs the **protective detectors** of the workflow (those
used by a constraint, plus ``pii`` and ``gliner-entities`` wherever they are declared) on
the exact user content an LLM executor is about to send. If a flag is raised, nothing is
sent: the execution fails with :class:`~petri_decide.errors.EgressBlocked` and the net
decides what comes next (``on_failure``), as for any failure.

Every executor is guarded (second round of 0.5.1): the built-in ``openai`` and
``pydantic-ai`` ones and **any Python function or object**, which may call a model
itself (the README's ``executors={"llm": analyze}``). Only an executor that declares
``sends_to_llm = False`` (local code; the built-in ``echo``) is left out. The content
checked is ``executor.outgoing_text(view)`` when the executor provides it, otherwise the
request text followed by the summary of the previous failures (what the built-in
executors send) and, for an executor that is not a built-in LLM executor, the task
``data`` it can read.

When the workflow declares no protective detector (no routing point, no ``pii``), the
built-in ``pii`` detector guards the executors.

Opt-out, for an executor allowed to read personal data (local model, under contract):
``egress_guard: false`` on the executor in YAML, ``egress_exempt=["name"]`` or
``egress_guard=False`` in Python. ``verify`` reports every executor left unguarded.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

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
    """Content ``executor`` would send for ``view`` (see the module)."""
    method = getattr(executor, "outgoing_text", None)
    if callable(method):
        text = method(view)
        if isinstance(text, str):
            return text
    text = default_outgoing_text(view)
    if not sends_to_llm(executor) and view.data:
        # Custom code reads the data too: check it as it could be sent.
        text += "\n\n" + json.dumps(dict(view.data), ensure_ascii=False, default=str)
    return text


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
