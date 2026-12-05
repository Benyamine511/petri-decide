"""Human review policies.

Each pair of ``human: approve`` / ``human: reject`` transitions designates a
``reviewer`` (``default`` by default). Each reviewer has its own policy: a claims expert
and a manager do not approve the same things.

A policy is a callable ``(TaskView) -> bool``: ``True`` = approved. In production, plug
in your workflow tool (ticket, approval queue...).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping
from typing import Any, Protocol, runtime_checkable

from ..errors import ConfigError
from ..execution.task import TaskView

__all__ = [
    "DEFAULT_REVIEWER",
    "HUMAN_TYPES",
    "ApproveAll",
    "HumanPolicy",
    "Interactive",
    "RejectAll",
    "RejectIfMatches",
    "build_policy",
    "safe_for_terminal",
]

DEFAULT_REVIEWER = "default"
HUMAN_TYPES = ("approve_all", "reject_all", "reject_if_matches", "interactive")


@runtime_checkable
class HumanPolicy(Protocol):
    """Contract of a human policy."""

    def __call__(self, task: TaskView) -> bool:
        """``True`` to approve, ``False`` to reject."""
        ...


class ApproveAll:
    """Approve everything: for trials only (0.7.0: warns, see :class:`AutoApprovalWarning`).

    Args:
        trial_only: the configuration declares the automatic approval a trial
            (``{type: approve_all, trial_only: true}``): no warning.
    """

    def __init__(self, *, trial_only: bool = False) -> None:
        self.trial_only = trial_only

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


def safe_for_terminal(text: str) -> str:
    r"""``text`` with control (Cc, except new line and tab) and format (Cf) characters escaped.

    >>> safe_for_terminal("ok\x1b[2K \u202e")
    'ok\\x1b[2K \\u202e'
    """
    return "".join(
        char
        if char in "\n\t" or unicodedata.category(char) not in ("Cc", "Cf")
        else char.encode("unicode_escape").decode("ascii")
        for char in text
    )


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
        r"""Display the task and wait for an answer.

        Control, format and bidi characters of the text and of the output are shown
        escaped (``\x1b``, ``\u202e``, 0.6.0): an output manipulated by prompt injection
        cannot rewrite the reviewer's screen.
        """
        self._show(f"[review {task.transition}] {safe_for_terminal(task.text)}")
        if task.output is not None:
            self._show(f"Output: {safe_for_terminal(str(task.output))}")
        return self._ask("Approve? [y/N] ").strip().casefold() in {"o", "oui", "y", "yes"}


def build_policy(name: str, spec: Mapping[str, Any]) -> HumanPolicy:
    """Instantiate the policy of the reviewer ``name`` described by ``spec``."""
    where = f"humans.{name}"
    kind = spec.get("type", "approve_all")
    extra = {"reject_if_matches": {"pattern"}, "approve_all": {"trial_only"}}.get(kind, set())
    unknown = sorted(set(spec) - {"type", *extra})
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {unknown}")
    if kind == "approve_all":
        trial_only = spec.get("trial_only", False)
        if not isinstance(trial_only, bool):
            raise ConfigError(f"{where}.trial_only: boolean expected")
        return ApproveAll(trial_only=trial_only)
    if kind == "reject_all":
        return RejectAll()
    if kind == "interactive":
        return Interactive()
    if kind == "reject_if_matches":
        if "pattern" not in spec:
            raise ConfigError(f"{where}.pattern: required")
        return RejectIfMatches(str(spec["pattern"]))
    raise ConfigError(f"{where}.type: unknown {kind!r} (expected: {', '.join(HUMAN_TYPES)})")
