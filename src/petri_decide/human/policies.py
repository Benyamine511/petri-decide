"""Human review policies.

Each pair of ``human: approve`` / ``human: reject`` transitions designates a
``reviewer`` (``default`` by default). Each reviewer has its own policy: a claims expert
and a manager do not approve the same things.

A policy is a callable ``(TaskView) -> bool``: ``True`` = approved. In production, plug
in your workflow tool (ticket, approval queue...).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any, Protocol, runtime_checkable

from ..errors import ConfigError
from ..execution.task import TaskView

DEFAULT_REVIEWER = "default"
HUMAN_TYPES = ("approve_all", "reject_all", "reject_if_matches", "interactive")


@runtime_checkable
class HumanPolicy(Protocol):
    """Contract of a human policy."""

    def __call__(self, task: TaskView) -> bool:
        """``True`` to approve, ``False`` to reject."""
        ...


class ApproveAll:
    """Approve everything (default value, handy for trials)."""

    def __call__(self, task: TaskView) -> bool:  # noqa: ARG002 (protocole HumanPolicy)
        """Always ``True``."""
        return True


class RejectAll:
    """Reject everything."""

    def __call__(self, task: TaskView) -> bool:  # noqa: ARG002 (protocole HumanPolicy)
        """Always ``False``."""
        return False


class RejectIfMatches:
    """Reject if the regular expression appears in the text or the last output.

    Args:
        pattern: regular expression (``re.search``).
    """

    def __init__(self, pattern: str) -> None:
        try:
            self._pattern = re.compile(pattern)
        except re.error as exc:
            raise ConfigError(f"invalid regular expression: {exc}") from None

    def __call__(self, task: TaskView) -> bool:
        """``False`` if the pattern is found."""
        haystack = f"{task.text}\n{task.output if task.output is not None else ''}"
        return self._pattern.search(haystack) is None


class Interactive:
    """Ask for approval in the terminal (``y``, ``yes``, ``o``, ``oui``: approve).

    Args:
        ask: function that asks the question and returns the answer (default ``input``);
            ``y``, ``yes``, ``o`` or ``oui`` approve.
        show: function that displays the task (default ``print``).
    """

    def __init__(
        self,
        ask: Callable[[str], str] = input,
        show: Callable[[str], None] = print,
    ) -> None:
        self._ask = ask
        self._show = show

    def __call__(self, task: TaskView) -> bool:
        """Display the task and wait for an answer."""
        self._show(f"[review {task.transition}] {task.text}")
        if task.output is not None:
            self._show(f"Output: {task.output}")
        return self._ask("Approve? [y/N] ").strip().casefold() in {"o", "oui", "y", "yes"}


def build_policy(name: str, spec: Mapping[str, Any]) -> HumanPolicy:
    """Instantiate the policy of the reviewer ``name`` described by ``spec``."""
    where = f"humans.{name}"
    kind = spec.get("type", "approve_all")
    allowed = {"type", "pattern"} if kind == "reject_if_matches" else {"type"}
    unknown = sorted(set(spec) - allowed)
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {unknown}")
    if kind == "approve_all":
        return ApproveAll()
    if kind == "reject_all":
        return RejectAll()
    if kind == "interactive":
        return Interactive()
    if kind == "reject_if_matches":
        if "pattern" not in spec:
            raise ConfigError(f"{where}.pattern: required")
        return RejectIfMatches(str(spec["pattern"]))
    raise ConfigError(f"{where}.type: unknown {kind!r} (expected: {', '.join(HUMAN_TYPES)})")
