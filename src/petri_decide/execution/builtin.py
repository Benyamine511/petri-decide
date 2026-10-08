"""Simple executors and common protocol.

An executor is any callable ``(TaskView) -> output``:

* return a value = success (the transition itself);
* return :class:`~petri_decide.execution.task.Outcome` = typed business outcome;
* raise :class:`~petri_decide.errors.ExecutionError` = recoverable failure (``on_failure``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from .._importing import import_callable
from .task import TaskView

__all__ = ["EchoExecutor", "Executor", "PythonExecutor", "import_callable"]


@runtime_checkable
class Executor(Protocol):
    """Contract of an executor."""

    def __call__(self, task: TaskView) -> Any:
        """Process the task and return its output (or an ``Outcome``)."""
        ...


class EchoExecutor:
    """Return the request text: for dry runs and tests."""

    def __call__(self, task: TaskView) -> Any:
        """Return ``task.text``."""
        return task.text

    def describe(self) -> dict[str, Any]:
        """Description for the provenance."""
        return {"type": "echo"}


class PythonExecutor:
    """Wrap a Python function ``(TaskView) -> output`` designated by its path.

    Args:
        callable_path: ``"module:function"`` of the function to call.
        base_dir: folder searched first for the module, during the import only.
    """

    def __init__(self, callable_path: str, base_dir: Path | None = None) -> None:
        self.callable_path = callable_path
        self._function = import_callable(callable_path, base_dir)

    def __call__(self, task: TaskView) -> Any:
        """Call the function."""
        return self._function(task)

    def describe(self) -> dict[str, Any]:
        """Description for the provenance."""
        return {"type": "python", "callable": self.callable_path}
