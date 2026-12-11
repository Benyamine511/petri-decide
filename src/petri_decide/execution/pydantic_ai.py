"""Executor based on the **Pydantic AI** Python framework (``[pydantic-ai]`` extra).

Guarantees applied:

* ``retries=0`` is imposed on the agent: no hidden retry, every retry goes through the
  net (hence through the formal proof);
* for an OpenAI or compatible model given by its name (``base_url``, ``openai:``
  prefix), the client is built by the executor with ``max_retries=0`` (no hidden SDK
  retry) and **every HTTP request sent is counted**, even if it fails;
* the transition's ``max_calls`` becomes ``UsageLimits(request_limit=...)``: an agent
  with tools cannot make more model requests than the proven bound;
* ``max_calls`` is also a **hard cap on the wire requests** (0.8.0): a capability wraps the
  model (``get_wrapper_model``) and counts, then vetoes **before sending**, each
  ``request`` / ``request_stream``. Pydantic AI calls them once per *continuation segment*
  (Anthropic ``pause_turn``, OpenAI background polling), which ``request_limit``
  deliberately does not count. A ``FallbackModel`` is refused (its internal attempts would
  be invisible): use the ``ModelFallback`` capability (``capabilities=[...]``). The *long
  decode* of Google stays inside the ``google-genai`` SDK and escapes the cap. Needs
  ``pydantic-ai >= 2.64``. See :mod:`petri_decide.execution._wire_budget`;
* ``max_retries: 0`` is sent with every model request (0.8.1, external audit of 0.8.0):
  Pydantic AI forwards ``ModelSettings["max_retries"]`` to the provider SDK, whose retries
  happen **under** the wire-request cap, so ``settings={"max_retries": 3}`` sent 4
  requests where ``max_calls=1`` allowed one. An explicit ``max_retries`` other than ``0``
  raises :class:`ConfigError` at construction; retries go through the net;
* an output that does not match ``output_type`` raises :class:`ExecutionError`.

With a model object (or another provider), the executor does not control the client:
it counts the requests that reach the model wrapper (each continuation segment, also a
request that fails, counted before it is sent). Since 0.8.1 the ``max_retries: 0`` setting
also disables the SDK retries of the providers that honor it (OpenAI, Anthropic, Groq,
Google, Mistral, Cohere...); a provider that ignores the setting (Pydantic AI then warns
with ``UnsupportedSettingWarning``) keeps its own retries, neither disabled nor counted.

``timeout`` (60 s by default, ``None`` = none) is a **total deadline** for the whole
call (all model requests and tools), as for ``OpenAICompatible``; when exceeded, it
raises :class:`ExecutionError` ("total deadline exceeded").

Optional settings, absent by default: ``temperature``, ``max_tokens`` and ``settings``
(any other Pydantic AI ``ModelSettings`` setting: ``top_p``, ``seed``, ``extra_body``, or
``timeout`` per HTTP request). An unreachable server also raises :class:`ExecutionError`.

The model can run locally: pass ``base_url`` (Ollama, vLLM...) and the model name, or a
Pydantic AI model object directly.
"""

from __future__ import annotations

import asyncio
import importlib
import os
from collections.abc import Mapping, Sequence
from typing import Any

from ..errors import BudgetExceeded, ConfigError, ExecutionError
from . import _wire_budget
from .feedback import summarize_errors
from .http_errors import explain_http_error
from .secrets import Secret, missing_key_error
from .settings import (
    DEFAULT_TIMEOUT,
    alias,
    check_base_url,
    check_generation_settings,
    check_timeout,
)
from .task import TaskView

__all__ = [
    "PydanticAIExecutor",
]

_OPENAI_PREFIXES = ("openai:", "openai-chat:")


def _openai_model_name(model: str) -> str | None:
    """Name of the OpenAI model (without prefix), or ``None`` for another provider."""
    for prefix in _OPENAI_PREFIXES:
        if model.startswith(prefix):
            return model[len(prefix) :]
    return None if ":" in model else model


def _model_settings(
    temperature: float | None,
    max_tokens: int | None,
    settings: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Merge the dedicated settings and ``settings``; ``None`` if nothing is set."""
    check_generation_settings(temperature, max_tokens)
    if settings is not None and not isinstance(settings, Mapping):
        raise TypeError("settings must be a dictionary of Pydantic AI settings")
    merged = dict(settings or {})
    if "max_retries" in merged:
        retries = merged["max_retries"]
        if isinstance(retries, bool) or not isinstance(retries, int) or retries != 0:
            raise ConfigError(
                f"settings.max_retries = {retries!r}: the retries of the provider SDK happen "
                "under the wire-request cap (max_calls) and would not be bounded; only 0 is "
                "accepted (0 is the default): retry through the net (on_failure)"
            )
    dedicated = {"temperature": temperature, "max_tokens": max_tokens}
    for name, value in dedicated.items():
        if value is None:
            continue
        if name in merged:
            raise ValueError(f"{name} is given twice (parameter and settings)")
        merged[name] = value
    return merged or None


class PydanticAIExecutor:
    """Run a ``pydantic_ai.Agent`` with the guarantees described in the module.

    API key (model given by its name): ``api_key``, or ``api_key_env`` **read again at
    each call** (rotation without restart), with or without ``base_url``. If the variable
    is absent or empty at the time of a call, the call fails (``ExecutionError``, message
    without value) instead of sending a replacement key. Without ``api_key`` or
    ``api_key_env``: with ``base_url``, local server without key; without ``base_url``,
    the provider's standard variable (``OPENAI_API_KEY``...), read by Pydantic AI.

    Args:
        model: model name (``"qwen2.5:7b"``, ``"openai:gpt-4o"``…) or Pydantic AI model
            object.
        base_url: OpenAI-compatible server (the model is then built with the current key).
        api_key: fixed key (``str`` or :class:`Secret`).
        api_key_env: environment variable of the key, read again at each call.
        output_type: output type of the agent (Pydantic class…); default ``str``.
        instructions: instructions (system prompt) of the agent.
        tools: tools of the agent (functions or Pydantic AI ``Tool``).
        temperature: temperature (not sent if ``None``).
        max_tokens: limit of generated tokens (sent as ``max_completion_tokens``).
        timeout: **total** deadline of the execution in seconds (default 60; ``None``:
            none).
        settings: other Pydantic AI ``ModelSettings`` (``top_p``, ``seed``…); a setting
            also given as a parameter raises ``ValueError``. ``max_retries`` other than
            ``0`` raises :class:`ConfigError` (0.8.1): ``max_retries: 0`` is always sent.
        system: former name of ``instructions`` (alias).
        output_model: former name of ``output_type`` (alias).
        egress_guard: ``False`` exempts this executor from the orchestrator's egress
            guard (0.6.0, see :mod:`petri_decide.execution.egress`). The guard checks the
            prompt; the results of the agent's own tools are not checked.
        allow_insecure_http: accept a plain ``http`` ``base_url`` to a host other than
            the loopback (0.6.0).
        capabilities: other Pydantic AI capabilities of the agent (0.8.0), e.g.
            ``ModelFallback("provider:model")`` to try other models: each attempt is
            counted by the wire-request cap, which is always placed first. A
            ``FallbackModel`` given as ``model`` raises :class:`ConfigError`.
    """

    sends_to_llm = True
    """Read by the orchestrator's egress guard (0.6.0)."""

    def __init__(
        self,
        model: Any,
        *,
        base_url: str | None = None,
        api_key: str | Secret | None = None,
        api_key_env: str | None = None,
        output_type: Any = None,
        instructions: str | None = None,
        tools: Sequence[Any] = (),
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = DEFAULT_TIMEOUT,
        settings: Mapping[str, Any] | None = None,
        system: str | None = None,
        output_model: Any = None,
        egress_guard: bool = True,
        allow_insecure_http: bool = False,
        capabilities: Sequence[Any] = (),
    ) -> None:
        if base_url is not None:
            check_base_url(base_url, allow_insecure_http)
        self.egress_guard = egress_guard
        instructions = alias("instructions", instructions, "system", system)
        output_type = alias("output_type", output_type, "output_model", output_model)
        if output_type is None:
            output_type = str
        self.timeout = check_timeout(timeout)
        self.instructions = instructions
        self.model_settings = _model_settings(temperature, max_tokens, settings)
        """Settings declared (``temperature``, ``max_tokens``, ``settings``); ``None`` if none."""
        # Sent with every request: no hidden SDK retry under the wire-request cap (0.8.1).
        self._sent_settings: dict[str, Any] = {**(self.model_settings or {}), "max_retries": 0}
        _wire_budget.require_wrapper_api()
        if not isinstance(model, str):
            _wire_budget.reject_fallback_model(model)
        pydantic_ai: Any = importlib.import_module("pydantic_ai")
        self._usage_limits = pydantic_ai.UsageLimits
        self._run_usage = importlib.import_module("pydantic_ai.usage").RunUsage
        exceptions: Any = importlib.import_module("pydantic_ai.exceptions")
        self._limit_error = exceptions.UsageLimitExceeded
        self._agent_errors = (exceptions.AgentRunError, exceptions.UserError)
        self._http_error = exceptions.ModelHTTPError
        self.model_name = model if isinstance(model, str) else type(model).__name__
        self.base_url = base_url
        self._api_key = Secret(api_key) if isinstance(api_key, str) and api_key else None
        if isinstance(api_key, Secret):
            self._api_key = api_key
        self._api_key_env = api_key_env or None
        has_key = self._api_key is not None or self._api_key_env is not None

        # Model built by us (at each call, with the current key)?
        self._openai_name: str | None = None
        if isinstance(model, str) and base_url:
            self._openai_name = model
        elif isinstance(model, str) and has_key:
            self._openai_name = _openai_model_name(model)
            if self._openai_name is None:
                raise ConfigError(
                    f"model {model!r}: api_key / api_key_env only apply to OpenAI or "
                    "compatible models ('openai:' prefix or base_url); for another "
                    "provider, set the environment variable it expects"
                )
        elif isinstance(model, str) and model.startswith(_OPENAI_PREFIXES):
            # OpenAI model without key option: standard variable, read again at each call.
            self._openai_name = _openai_model_name(model)
            self._api_key_env = "OPENAI_API_KEY"
        elif has_key:
            raise ConfigError(
                "api_key / api_key_env only apply to a model given by its name; a "
                "Pydantic AI model object already carries its own configuration"
            )
        if self._openai_name is not None:
            self._openai: Any = importlib.import_module("openai")
            self._openai_models: Any = importlib.import_module("pydantic_ai.models.openai")
            self._providers: Any = importlib.import_module("pydantic_ai.providers.openai")
            # Reference model of the agent; each call replaces it with a model built with
            # the key read at that moment (see _call).
            model = self._build_model(self._openai.AsyncOpenAI(base_url=base_url, api_key="-"))
        self.output_type = output_type
        self._agent = pydantic_ai.Agent(
            model,
            output_type=output_type,
            instructions=instructions,
            retries=0,
            tools=list(tools),
            capabilities=[_wire_budget.wire_capability(), *capabilities],
        )

    def __repr__(self) -> str:
        return f"PydanticAIExecutor(model={self.model_name!r})"

    def describe(self) -> dict[str, Any]:
        """Description for the provenance (without secret)."""
        return {"type": "pydantic-ai", "model": self.model_name, "base_url": self.base_url}

    @staticmethod
    def outgoing_text(task: TaskView) -> str:
        """Prompt sent for ``task`` (checked by the egress guard, 0.6.0).

        Previous failures help the model correct itself; bounded, cleaned summary (never
        the raw body of a server error).
        """
        prompt = task.text
        if task.errors:
            prompt += "\n\nPrevious failed attempts:\n" + summarize_errors(task.errors)
        return prompt

    # -- key and model ---------------------------------------------------------------

    def _current_key(self) -> str:
        """Key to use for this call (variable read now)."""
        if self._api_key is not None:
            return self._api_key.reveal()
        if self._api_key_env is not None:
            value = os.environ.get(self._api_key_env)
            if not value:
                raise missing_key_error(self._api_key_env, self.model_name)
            return value
        return "none"  # local server (base_url) without authentication

    def _build_model(self, client: Any) -> Any:
        provider = self._providers.OpenAIProvider(openai_client=client)
        return self._openai_models.OpenAIChatModel(self._openai_name, provider=provider)

    # -- execution -------------------------------------------------------------------

    def __call__(self, task: TaskView) -> Any:
        """Run the agent within the limit of ``max_calls`` model requests."""
        if task.max_calls < 1:
            raise BudgetExceeded("max_calls = 0: no model call allowed")
        prompt = self.outgoing_text(task)
        limits = self._usage_limits(request_limit=task.max_calls)
        usage = self._run_usage()
        sent = _Sent()
        budget = _wire_budget.WireBudget(max(task.max_calls - task.calls_used, 0))
        try:
            result = asyncio.run(self._within_deadline(prompt, limits, usage, sent, budget))
        except TimeoutError:
            self._record(task, budget, sent, failing=True)
            raise ExecutionError(
                f"total deadline exceeded ({self.timeout:g} s) waiting for the model "
                f"{self.model_name!r}"
            ) from None
        except self._limit_error as exc:
            self._record(task, budget, sent, failing=True)
            raise BudgetExceeded(f"request limit reached: {exc}") from None
        except self._agent_errors as exc:
            self._record(task, budget, sent, failing=True)
            status = getattr(exc, "status_code", None)
            if isinstance(exc, self._http_error) and isinstance(status, int):
                key_env = self._api_key_env or ("api_key" if self._api_key is not None else None)
                raise ExecutionError(
                    explain_http_error(
                        status, url=self.base_url, model=self.model_name, key_env=key_env
                    )
                ) from None
            raise ExecutionError(f"{type(exc).__name__}: {exc}") from None
        except BaseException:
            self._record(task, budget, sent, failing=True)
            raise
        self._record(task, budget, sent, failing=False)
        return result.output

    def _record(
        self, task: TaskView, budget: _wire_budget.WireBudget, sent: _Sent, *, failing: bool
    ) -> None:
        """Count the requests actually sent: HTTP (client built by us), else the wire cap."""
        n = sent.count if self._openai_name is not None else budget.used
        try:
            task.record(n)
        except BudgetExceeded:
            if not failing:
                raise

    async def _within_deadline(
        self, prompt: str, limits: Any, usage: Any, sent: _Sent, budget: _wire_budget.WireBudget
    ) -> Any:
        """Full call (all requests and tools included) within the ``timeout`` deadline."""
        if self.timeout is None:
            return await self._call(prompt, limits, usage, sent, budget)
        return await asyncio.wait_for(self._call(prompt, limits, usage, sent, budget), self.timeout)

    async def _call(
        self, prompt: str, limits: Any, usage: Any, sent: _Sent, budget: _wire_budget.WireBudget
    ) -> Any:
        """Run the agent with ``budget`` as the wire-request budget of this call."""
        with _wire_budget.wire_budget_scope(budget):
            return await self._send(prompt, limits, usage, sent)

    async def _send(self, prompt: str, limits: Any, usage: Any, sent: _Sent) -> Any:
        if self._openai_name is None:
            return await self._agent.run(
                prompt, usage_limits=limits, usage=usage, model_settings=self._sent_settings
            )
        key = self._current_key()

        async def count(request: Any) -> None:  # noqa: ARG001 (httpx hook signature)
            sent.count += 1

        # Fresh client at each call (current key), without hidden SDK retry, with an
        # HTTP request counter; closed at the end of the call.
        http_client = self._openai.DefaultAsyncHttpxClient(event_hooks={"request": [count]})
        async with self._openai.AsyncOpenAI(
            base_url=self.base_url, api_key=key, max_retries=0, http_client=http_client
        ) as client:
            try:
                return await self._agent.run(
                    prompt,
                    model=self._build_model(client),
                    usage_limits=limits,
                    usage=usage,
                    model_settings=self._sent_settings,
                )
            except Exception as exc:
                network = self._network_error(exc)
                if network is None:
                    raise
                raise network from None

    def _network_error(self, exc: BaseException) -> ExecutionError | None:
        """Turn an exceeded deadline or an unreachable server into a clear message.

        The SDK error can be wrapped by Pydantic AI; ``None`` for any other error.
        """
        seen: BaseException | None = exc
        for _ in range(4):
            if seen is None:
                return None
            if isinstance(seen, self._openai.APITimeoutError):
                limit = (self.model_settings or {}).get("timeout")
                detail = f" ({limit:g} s)" if isinstance(limit, int | float) else ""
                return ExecutionError(f"deadline exceeded{detail} waiting for the model")
            if isinstance(seen, self._openai.APIConnectionError):
                return ExecutionError(f"unreachable server ({self.base_url or 'OpenAI API'})")
            seen = seen.__cause__
        return None


class _Sent:
    """Counter of HTTP requests sent during a call."""

    __slots__ = ("count",)

    def __init__(self) -> None:
        self.count = 0
