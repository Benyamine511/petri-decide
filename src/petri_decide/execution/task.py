"""State of a run and immutable view passed to the executors.

* :class:`Task` is the **mutable** state of a run, held by the engine. Only hooks (run
  sequentially) receive it.
* :class:`TaskView` is a **read-only copy** given to each executor. Since several
  executors may run in parallel (fan-out), none can modify the shared state: an
  executor returns a value, and the net (``store`` key) writes it to ``task.data``
  after the batch.

The read-only view is **deep**: the nested dictionaries and lists of the view are
:class:`FrozenDict` / :class:`FrozenList` (subclasses of ``dict`` / ``list``, so
``json.dumps``, ``isinstance`` and ``dict(...)`` work, but any modification raises
``TypeError``), sets become ``frozenset`` and other objects (Pydantic models...) are
**copies** owned by the view.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from ..errors import BudgetExceeded

__all__ = [
    "CallCounter",
    "FrozenDict",
    "FrozenList",
    "Outcome",
    "Task",
    "TaskView",
    "freeze",
]

_READONLY = (
    "read-only view (TaskView): an executor does not modify the run's state, it returns "
    "a value; declare `store: key` on the transition to write it to task.data "
    "(modifiable copy: dict(value), list(value) or copy.deepcopy(value))"
)


def _readonly(self: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: ARG001 (any signature)
    raise TypeError(_READONLY)


class FrozenDict(dict[Any, Any]):
    """Read-only ``dict`` (executor view); ``dict(d)``: modifiable copy."""

    __slots__ = ()
    __setitem__ = __delitem__ = __ior__ = _readonly
    clear = pop = popitem = setdefault = update = _readonly

    def __reduce__(self) -> Any:  # copy / deepcopy / pickle: an ordinary dict
        return (dict, (dict(self),))


class FrozenList(list[Any]):
    """Read-only ``list`` (executor view); ``list(l)``: modifiable copy."""

    __slots__ = ()
    __setitem__ = __delitem__ = __iadd__ = __imul__ = _readonly
    append = extend = insert = pop = remove = clear = sort = reverse = _readonly

    def __reduce__(self) -> Any:
        return (list, (list(self),))


_IMMUTABLE = (str, bytes, int, float, complex, bool, type(None), frozenset)


def freeze(value: Any) -> Any:
    """Deeply immutable copy of ``value`` (see the module)."""
    if isinstance(value, _IMMUTABLE):
        return value
    if isinstance(value, Mapping):
        return FrozenDict({k: freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return FrozenList(freeze(v) for v in value)
    if isinstance(value, tuple) and not hasattr(value, "_fields"):
        return tuple(freeze(v) for v in value)
    if isinstance(value, set):
        return frozenset(value)
    try:  # any object (Pydantic model, dataclass...): copy owned by the view
        return copy.deepcopy(value)
    except Exception:  # noqa: BLE001 (object not copyable, lock, connection...: shared as is)
        return value


@dataclass(frozen=True)
class Outcome:
    """Typed business outcome returned by an executor.

    ``Outcome("refuse", details)`` fires the transition declared in
    ``outcomes: {refuse: ...}``. It is the way to express a **business decision**
    (refusal, amount above the cap...) without disguising it as a technical failure.

    Example:
        >>> def pay(task):
        ...     if task.data["amount"] > 1000:
        ...         return Outcome("cap", {"amount": task.data["amount"]})
        ...     return {"transfer": task.data["amount"]}
    """

    name: str
    output: Any = None


class CallCounter:
    """Count the calls of an executor during a transition and enforce ``max_calls``.

    Args:
        limit: maximal number of calls (``max_calls`` of the execution).
    """

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0

    def charge(self, n: int = 1) -> None:
        """Declare ``n`` calls; raises :class:`BudgetExceeded` beyond the limit."""
        if n < 0:
            raise ValueError("n must be positive")
        if self.used + n > self.limit:
            raise BudgetExceeded(f"call budget exceeded ({self.used + n} > {self.limit})")
        self.used += n

    def record(self, n: int) -> None:
        """Record ``n`` calls **already made**, even beyond the limit.

        For an executor that can only count afterwards (third-party library, failure
        during a call): the count stays exact, then :class:`BudgetExceeded` is raised if
        the limit is exceeded.
        """
        if n < 0:
            raise ValueError("n must be positive")
        self.used += n
        if self.used > self.limit:
            raise BudgetExceeded(f"call budget exceeded ({self.used} > {self.limit})")


@dataclass(frozen=True)
class TaskView:
    """Read-only view of a run, given to an executor or a human policy."""

    run_id: str
    transition: str
    text: str
    data: Mapping[str, Any]
    output: Any
    outputs: Mapping[str, Any]
    errors: tuple[str, ...]
    max_calls: int
    _counter: CallCounter = field(repr=False, compare=False)

    def charge(self, n: int = 1) -> None:
        """Call before each model call: enforces ``max_calls``.

        The provided executors call it themselves. A custom executor that calls it gets
        the same bound proven by ``verify``.
        """
        self._counter.charge(n)

    def record(self, n: int) -> None:
        """Record ``n`` calls already made.

        They are counted even on failure or overrun; raises :class:`BudgetExceeded` if
        ``max_calls`` is exceeded.
        """
        self._counter.record(n)

    @property
    def calls_used(self) -> int:
        """Calls already declared during this transition."""
        return self._counter.used


@dataclass
class Task:
    """Mutable state of a run (held by the engine; received by the hooks)."""

    run_id: str
    text: str
    data: dict[str, Any] = field(default_factory=dict)
    output: Any = None
    outputs: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def view(self, transition: str, max_calls: int) -> tuple[TaskView, CallCounter]:
        """Immutable view for an executor, with its call counter."""
        counter = CallCounter(max_calls)
        snapshot = TaskView(
            run_id=self.run_id,
            transition=transition,
            text=self.text,
            data=MappingProxyType({k: freeze(v) for k, v in self.data.items()}),
            output=freeze(self.output),
            outputs=MappingProxyType({k: freeze(v) for k, v in self.outputs.items()}),
            errors=tuple(self.errors),
            max_calls=max_calls,
            _counter=counter,
        )
        return snapshot, counter
