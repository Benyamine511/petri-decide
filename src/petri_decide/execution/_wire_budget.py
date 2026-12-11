"""Hard cap on the **wire requests** of one ``PydanticAIExecutor`` call.

Why a capability: Pydantic AI's ``UsageLimits(request_limit=...)`` bounds the *steps of the
agent*, not the network requests. The continuation segments of one step (Anthropic
``pause_turn``, OpenAI background polling) are deliberately not counted there (pydantic-ai
#8498), so a step can send up to 10 generation continuations or 1 000 background polls on
the wire. The public way to bound them (confirmed by the Pydantic AI maintainers) is a
capability whose ``get_wrapper_model`` returns a ``WrapperModel``: the continuation loop
calls the wrapped model's ``request`` / ``request_stream`` **once per segment**, after
``prepare_model_request``. The wrapper counts and raises *before* delegating, so a vetoed
request never leaves (Pydantic AI then cancels the server-side job).

Exact count (no double count): ``prepare_model_request`` runs once per *attempt* and is not
used here; only the wrapper counts, once per ``request`` / ``request_stream``.

Two limits, to know:

* ``FallbackModel`` is seen by the wrapper as **one** model: its internal attempts would be
  invisible, so the executor refuses it (:class:`~petri_decide.errors.ConfigError`). Use the
  ``pydantic_ai.capabilities.ModelFallback`` capability instead
  (``PydanticAIExecutor(model, capabilities=[ModelFallback("provider:model")])``): each
  attempt goes through the wrapper and is counted.
* The *long decode* of Google (``google-genai``) continues **inside the Google SDK**: those
  requests do not go through ``Model.request`` and are not seen by this cap.

Only ``request`` and ``request_stream`` are counted: the executor enables neither history
compaction nor token counting by the provider.

The budget of the call is carried by a :class:`~contextvars.ContextVar` (one budget per
call, also with several calls in parallel threads or tasks); without a budget in scope the
wrapper fails closed instead of sending without a bound.

This module does not import ``pydantic_ai`` at import time (optional extra): the classes
that need it are built on first use.
"""

from __future__ import annotations

import importlib
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from functools import cache
from typing import Any

from ..errors import BudgetExceeded, ConfigError

__all__ = [
    "MIN_PYDANTIC_AI",
    "WireBudget",
    "current_budget",
    "reject_fallback_model",
    "require_wrapper_api",
    "wire_budget_scope",
    "wire_capability",
]

MIN_PYDANTIC_AI = "2.64"
"""First ``pydantic-ai`` release with both ``AbstractCapability.get_wrapper_model`` (2.62) and
the ``ModelFallback`` capability (2.64) that replaces ``FallbackModel``."""


class WireBudget:
    """Wire requests allowed for one call; ``reserve`` is called before each request.

    Args:
        limit: maximal number of requests sent (``>= 0``).
    """

    __slots__ = ("limit", "used")

    def __init__(self, limit: int) -> None:
        if limit < 0:
            raise ValueError("limit must be >= 0")
        self.limit = limit
        self.used = 0

    def reserve(self) -> None:
        """Count one request about to be sent; veto it (``BudgetExceeded``) beyond the limit.

        A vetoed request is not counted: it was not sent.
        """
        if self.used >= self.limit:
            raise BudgetExceeded(
                f"wire request limit reached ({self.limit}): the next request to the model "
                "was not sent"
            )
        self.used += 1


_current: ContextVar[WireBudget | None] = ContextVar("petri_wire_budget", default=None)


def current_budget() -> WireBudget | None:
    """Budget of the call in progress in this context, or ``None``."""
    return _current.get()


@contextmanager
def wire_budget_scope(budget: WireBudget) -> Iterator[WireBudget]:
    """Make ``budget`` the budget of the current context (restored on exit)."""
    token = _current.set(budget)
    try:
        yield budget
    finally:
        _current.reset(token)


def _reserve() -> None:
    budget = _current.get()
    if budget is None:
        raise ConfigError(
            "no wire budget in scope: the wire-request cap only works inside "
            "PydanticAIExecutor (refusing to send without a bound)"
        )
    budget.reserve()


def require_wrapper_api() -> None:
    """Refuse a ``pydantic-ai`` older than ``MIN_PYDANTIC_AI`` (the cap would not apply).

    ``get_wrapper_model`` exists since 2.62 and the ``ModelFallback`` capability (the
    replacement of ``FallbackModel``) since 2.64: both are required.
    """
    message = (
        f"the wire-request cap needs pydantic-ai >= {MIN_PYDANTIC_AI} "
        "(AbstractCapability.get_wrapper_model and ModelFallback): "
        "pip install -U 'petri-decide[pydantic-ai]'"
    )
    importlib.import_module("pydantic_ai")  # extra missing: the usual ModuleNotFoundError
    try:
        capabilities: Any = importlib.import_module("pydantic_ai.capabilities")
    except ImportError:
        raise ConfigError(message) from None
    if not hasattr(capabilities.AbstractCapability, "get_wrapper_model") or not hasattr(
        capabilities, "ModelFallback"
    ):
        raise ConfigError(message)


def reject_fallback_model(model: Any) -> None:
    """Refuse a ``FallbackModel`` (also hidden in wrappers): its attempts are invisible.

    Raises:
        ConfigError: use the ``ModelFallback`` capability instead.
    """
    fallback: Any = importlib.import_module("pydantic_ai.models.fallback").FallbackModel
    seen: set[int] = set()
    while model is not None and id(model) not in seen:
        if isinstance(model, fallback):
            raise ConfigError(
                "FallbackModel is seen as a single model: its internal attempts would escape "
                "the wire-request cap. Use the pydantic_ai.capabilities.ModelFallback "
                "capability instead: PydanticAIExecutor(model, "
                "capabilities=[ModelFallback('provider:model')])"
            )
        seen.add(id(model))
        model = getattr(model, "wrapped", None)


def _is_wrapped(model: Any, wrapper: type) -> bool:
    seen: set[int] = set()
    while model is not None and id(model) not in seen:
        if isinstance(model, wrapper):
            return True
        seen.add(id(model))
        model = getattr(model, "wrapped", None)
    return False


@cache
def _classes() -> tuple[type, type]:
    """``(WrapperModel subclass, capability class)``, built on first use."""
    capabilities: Any = importlib.import_module("pydantic_ai.capabilities")
    wrapper_base: Any = importlib.import_module("pydantic_ai.models.wrapper").WrapperModel

    class _WireCountingModel(wrapper_base):  # type: ignore[misc]
        """Counts and vetoes each request **before** it is sent (1 per segment)."""

        async def request(self, messages: Any, model_settings: Any, parameters: Any) -> Any:
            _reserve()
            return await super().request(messages, model_settings, parameters)

        @asynccontextmanager
        async def request_stream(
            self, messages: Any, model_settings: Any, parameters: Any, run_context: Any = None
        ) -> AsyncIterator[Any]:
            _reserve()
            async with super().request_stream(
                messages, model_settings, parameters, run_context
            ) as streamed:
                yield streamed

    class _WireRequestCap(capabilities.AbstractCapability):  # type: ignore[misc]
        """Capability: every model that serves an attempt is wrapped by the counter."""

        def get_wrapper_model(self, model: Any) -> Any:
            reject_fallback_model(model)
            if _is_wrapped(model, _WireCountingModel):
                return None  # already counted: never twice
            return _WireCountingModel(model)

    return _WireCountingModel, _WireRequestCap


def wire_capability() -> Any:
    """A new capability that counts the wire requests against the budget in scope.

    Put it **first** in an agent's capabilities: the first capability wraps outermost, so
    it vetoes before any other wrapper.
    """
    require_wrapper_api()
    return _classes()[1]()
