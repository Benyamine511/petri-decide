"""Exécutant basé sur le framework Python **Pydantic AI** (extra ``[pydantic-ai]``).

Garanties appliquées :

* ``retries=0`` est imposé à l'agent : aucune nouvelle tentative cachée, toutes les
  reprises passent par le réseau (et donc par la preuve formelle) ;
* ``max_calls`` de la transition devient ``UsageLimits(request_limit=...)`` : un agent
  avec outils ne peut pas faire plus de requêtes au modèle que la borne prouvée ;
* une sortie non conforme à ``output_type`` lève :class:`ExecutionError`.

Le modèle peut tourner en local : passez ``base_url`` (Ollama, vLLM...) et le nom du
modèle, ou directement un objet modèle Pydantic AI.
"""

from __future__ import annotations

import importlib
from collections.abc import Sequence
from typing import Any

from ..errors import BudgetExceeded, ExecutionError
from .secrets import Secret, resolve_secret
from .task import TaskView


class PydanticAIExecutor:
    """Exécute un ``pydantic_ai.Agent`` avec les garanties décrites dans le module."""

    def __init__(
        self,
        model: Any,
        *,
        base_url: str | None = None,
        api_key: str | Secret | None = None,
        api_key_env: str | None = None,
        output_type: Any = str,
        instructions: str | None = None,
        tools: Sequence[Any] = (),
    ) -> None:
        pydantic_ai: Any = importlib.import_module("pydantic_ai")
        self._usage_limits = pydantic_ai.UsageLimits
        exceptions: Any = importlib.import_module("pydantic_ai.exceptions")
        self._limit_error = exceptions.UsageLimitExceeded
        self._agent_errors = (exceptions.AgentRunError, exceptions.UserError)
        self.model_name = model if isinstance(model, str) else type(model).__name__
        self.base_url = base_url
        if isinstance(model, str) and base_url:
            openai_models: Any = importlib.import_module("pydantic_ai.models.openai")
            providers: Any = importlib.import_module("pydantic_ai.providers.openai")
            key = resolve_secret(api_key, api_key_env)
            provider = providers.OpenAIProvider(
                base_url=base_url, api_key=key.reveal() if key else "none"
            )
            model = openai_models.OpenAIChatModel(model, provider=provider)
        self._agent = pydantic_ai.Agent(
            model,
            output_type=output_type,
            instructions=instructions,
            retries=0,
            tools=list(tools),
        )

    def __repr__(self) -> str:
        return f"PydanticAIExecutor(model={self.model_name!r})"

    def describe(self) -> dict[str, Any]:
        """Description pour la provenance (sans secret)."""
        return {"type": "pydantic-ai", "model": self.model_name, "base_url": self.base_url}

    def __call__(self, task: TaskView) -> Any:
        """Lance l'agent dans la limite de ``max_calls`` requêtes au modèle."""
        if task.max_calls < 1:
            raise BudgetExceeded("max_calls = 0 : aucun appel au modèle autorisé")
        prompt = task.text
        if task.errors:
            prompt += "\n\nTentatives précédentes en échec :\n" + "\n".join(
                f"- {e}" for e in task.errors
            )
        try:
            result = self._agent.run_sync(
                prompt, usage_limits=self._usage_limits(request_limit=task.max_calls)
            )
        except self._limit_error as exc:
            raise BudgetExceeded(f"limite de requêtes atteinte : {exc}") from None
        except self._agent_errors as exc:
            raise ExecutionError(f"{type(exc).__name__}: {exc}") from None
        usage = result.usage() if callable(result.usage) else result.usage
        task.charge(int(getattr(usage, "requests", 1)))
        return result.output
