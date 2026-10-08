"""Exécutants : contrat, vue immuable de la tâche, issues typées et adaptateurs LLM."""

from .builtin import EchoExecutor, Executor, PythonExecutor, import_callable
from .factory import EXECUTOR_TYPES, build_executor
from .openai_compat import OpenAICompatible, extract_json
from .pydantic_ai import PydanticAIExecutor
from .secrets import Secret, redact, resolve_secret
from .task import CallCounter, Outcome, Task, TaskView

__all__ = [
    "EXECUTOR_TYPES",
    "CallCounter",
    "EchoExecutor",
    "Executor",
    "OpenAICompatible",
    "Outcome",
    "PydanticAIExecutor",
    "PythonExecutor",
    "Secret",
    "Task",
    "TaskView",
    "build_executor",
    "extract_json",
    "import_callable",
    "redact",
    "resolve_secret",
]
