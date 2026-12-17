"""Executor for any server exposing ``/chat/completions`` in the OpenAI format.

No dependency (``urllib``). Works locally (Ollama, vLLM, TGI, LM Studio) as well as with
a remote provider (OpenAI, Mistral, Groq...). With ``output_type`` (a Pydantic
``BaseModel``, ``[pydantic]`` extra), the response is validated and a validation failure
raises :class:`~petri_decide.errors.ExecutionError`: the net then decides what comes
next (``on_failure``, new attempt within the budget...).

One execution = **one** model call, counted in ``max_calls``. There is no hidden retry:
every retry goes through the net, hence through the proof.

Optional settings (defaults unchanged): ``temperature`` (0.0; ``None`` = do not send it,
for models that refuse it), ``max_tokens`` (``None`` = no limit sent) and ``settings``
(fields added as is to the request: ``top_p``, ``seed``...).

``timeout`` is a **total deadline** (connection, sending, waiting and reading the
response): a server that trickles its response does not hold the execution beyond it.
The response is also bounded in size (``max_response_bytes``).

**After the deadline.** The call runs in a worker thread; at the deadline the executor
raises :class:`~petri_decide.errors.ExecutionError` and the thread is left to finish on
its own (each socket operation is bounded by ``timeout`` and the read stops at the next
chunk; name resolution is not bounded by Python). Such threads are counted: beyond
``max_abandoned_calls`` still alive, a new call is refused with
:class:`~petri_decide.errors.NotExecuted` before anything is sent. A timeout says
nothing about the server side: behind an effect store
(:class:`~petri_decide.execution.idempotency.Idempotent`, ADR 0004) it makes the effect
UNKNOWN, never failed-and-retried.

**Idempotency key.** With ``idempotency_header`` (for example ``"Idempotency-Key"``),
the execution's :attr:`~petri_decide.execution.task.TaskView.idempotency_key` is sent in
that header (its SHA-256 as ``sha256:<hex>`` when it is not printable ASCII or longer
than 255 characters). Whether the provider deduplicates on it is up to the provider:
check its documentation; petri-decide does not assume it.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

from ..errors import ExecutionError, NotExecuted
from .feedback import summarize_errors
from .http_errors import explain_http_error
from .secrets import Secret, redact, require_secret
from .settings import (
    DEFAULT_TIMEOUT,
    alias,
    check_base_url,
    check_generation_settings,
    check_timeout,
)
from .task import TaskView

__all__ = [
    "DEFAULT_MAX_ABANDONED_CALLS",
    "DEFAULT_MAX_RESPONSE_BYTES",
    "OpenAICompatible",
    "Opener",
    "extract_json",
]

_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)

Opener = Callable[..., Any]

DEFAULT_MAX_RESPONSE_BYTES = 10 * 1024 * 1024
DEFAULT_MAX_ABANDONED_CALLS = 16
"""Calls still running after their deadline beyond which a new call is refused."""
_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_|~0-9A-Za-z-]{1,64}$")
_HEADER_SAFE = re.compile(r"^[!-~]{1,255}$")
_RESERVED_BODY = frozenset(
    {"model", "messages", "temperature", "max_tokens", "response_format", "stream"}
)
_CHUNK = 64 * 1024


class _TooLarge(Exception):
    pass


class _Cancelled(Exception):
    pass


def extract_json(content: str) -> str:
    """Isolate the JSON object of a response (removes the ``` fences and surrounding text).

    Args:
        content: text of the model's response.
    """
    fenced = _FENCE.match(content)
    if fenced:
        content = fenced.group(1)
    start, end = content.find("{"), content.rfind("}")
    if start == -1 or end < start:
        raise ExecutionError("the response contains no JSON object")
    return content[start : end + 1]


class OpenAICompatible:
    """Call a model through the OpenAI-compatible ``chat/completions`` API.

    Args:
        model: name of the model at the provider (``"mistral-small-latest"``…).
        base_url: address of the OpenAI-compatible server, with ``/v1`` (default: local
            Ollama).
        api_key: fixed key (``str`` or :class:`Secret`); prefer ``api_key_env``.
        api_key_env: environment variable of the key, read again at each call; absent or
            empty: ``ExecutionError`` without sending anything. Without a key: server
            without authentication.
        instructions: system prompt.
        output_type: ``pydantic.BaseModel`` class; the JSON response is validated against it.
        temperature: temperature sent (default ``0.0``; ``None``: not sent).
        max_tokens: limit of generated tokens (not sent if ``None``).
        settings: fields added as is to the request (``top_p``, ``seed``…); cannot
            redefine ``model``, ``messages``, ``temperature``, ``max_tokens``,
            ``response_format`` or ``stream``.
        timeout: **total** deadline of the call in seconds (default 60; ``None``: none).
        json_mode: sends ``response_format: {"type": "json_object"}``.
        headers: additional HTTP headers.
        opener: replacement for ``urllib.request.urlopen`` (tests, custom proxy).
        max_response_bytes: maximal size of the response (default 10 MiB).
        system: former name of ``instructions`` (alias).
        output_model: former name of ``output_type`` (alias).
        extra_body: former name of ``settings`` (alias). Giving a name and its alias raises
            ``ValueError``.
        egress_guard: ``False`` exempts this executor from the orchestrator's egress
            guard (0.6.0, see :mod:`petri_decide.execution.egress`): only for a model
            allowed to read personal data.
        allow_insecure_http: accept plain ``http`` to a host other than the loopback
            (0.6.0; refused by default: the key and the prompts would travel in clear).
        idempotency_header: HTTP header carrying the execution's idempotency key
            (``None``: not sent). Only useful if the provider honours it.
        max_abandoned_calls: calls still running after their deadline beyond which a
            new call is refused without sending (default 16).
    """

    def __init__(
        self,
        model: str,
        *,
        base_url: str = "http://localhost:11434/v1",
        api_key: str | Secret | None = None,
        api_key_env: str | None = None,
        instructions: str | None = None,
        output_type: type[Any] | None = None,
        temperature: float | None = 0.0,
        max_tokens: int | None = None,
        settings: Mapping[str, Any] | None = None,
        timeout: float | None = DEFAULT_TIMEOUT,
        json_mode: bool = False,
        headers: Mapping[str, str] | None = None,
        opener: Opener | None = None,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        system: str | None = None,
        output_model: type[Any] | None = None,
        extra_body: Mapping[str, Any] | None = None,
        egress_guard: bool = True,
        allow_insecure_http: bool = False,
        idempotency_header: str | None = None,
        max_abandoned_calls: int = DEFAULT_MAX_ABANDONED_CALLS,
    ) -> None:
        check_base_url(base_url, allow_insecure_http)
        if idempotency_header is not None and not (
            isinstance(idempotency_header, str) and _HEADER_NAME.match(idempotency_header)
        ):
            raise ValueError("idempotency_header must be an HTTP header name")
        if (
            isinstance(max_abandoned_calls, bool)
            or not isinstance(max_abandoned_calls, int)
            or max_abandoned_calls < 1
        ):
            raise ValueError("max_abandoned_calls must be an integer >= 1")
        instructions = alias("instructions", instructions, "system", system)
        output_type = alias("output_type", output_type, "output_model", output_model)
        extra_body = alias("settings", settings, "extra_body", extra_body)
        if output_type is not None and not hasattr(output_type, "model_validate_json"):
            raise TypeError("output_type must be a pydantic.BaseModel class")
        timeout = check_timeout(timeout)
        if extra_body is not None and not isinstance(extra_body, Mapping):
            raise TypeError("settings must be a dictionary of request fields")
        if max_response_bytes < 1:
            raise ValueError("max_response_bytes must be >= 1")
        check_generation_settings(temperature, max_tokens)
        reserved = sorted(set(extra_body or {}) & _RESERVED_BODY)
        if reserved:
            raise ValueError(
                f"settings (extra_body) cannot redefine {reserved}: use the dedicated parameters"
            )
        self.model = model
        self.egress_guard = egress_guard
        self.base_url = base_url.rstrip("/")
        self._api_key = Secret(api_key) if isinstance(api_key, str) and api_key else api_key
        self._api_key_env = api_key_env
        self.instructions = instructions
        self.output_type = output_type
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.settings = dict(extra_body or {})
        self.timeout = timeout
        self.json_mode = json_mode
        self._headers = dict(headers or {})
        self._opener: Opener = opener or urllib.request.urlopen
        self.max_response_bytes = max_response_bytes
        self.idempotency_header = idempotency_header
        self.max_abandoned_calls = max_abandoned_calls
        self._abandoned: set[threading.Thread] = set()
        self._abandoned_lock = threading.Lock()

    # Former names (read aliases): system, output_model, extra_body.
    @property
    def system(self) -> str | None:
        """Alias of :attr:`instructions` (name before 0.4)."""
        return self.instructions

    @property
    def output_model(self) -> type[Any] | None:
        """Alias of :attr:`output_type` (name before 0.4)."""
        return self.output_type

    @property
    def extra_body(self) -> dict[str, Any]:
        """Alias of :attr:`settings` (former name, kept)."""
        return self.settings

    def _key_env_name(self) -> str | None:
        if self._api_key_env:
            return self._api_key_env
        return "api_key" if self._api_key is not None else None

    def __repr__(self) -> str:
        return f"OpenAICompatible(model={self.model!r}, base_url={self.base_url!r})"

    sends_to_llm = True
    """Read by the orchestrator's egress guard (0.6.0)."""

    def describe(self) -> dict[str, Any]:
        """Description for the provenance (without secret)."""
        return {"type": "openai", "model": self.model, "base_url": self.base_url}

    def outgoing_text(self, task: TaskView) -> str:
        """User content sent for ``task`` (checked by the egress guard, 0.6.0)."""
        return self._messages(task)[-1]["content"]

    def _messages(self, task: TaskView) -> list[dict[str, str]]:
        system = self.instructions or ""
        if self.output_type is not None:
            schema = json.dumps(self.output_type.model_json_schema(), ensure_ascii=False)
            instruction = "Answer only with a valid JSON object that follows this schema:\n"
            # Separate paragraph from the user's system prompt (in 0.3.0, lstrip() glued
            # both together: "…short.Answer only…").
            system = "\n\n".join(part for part in (system.rstrip(), instruction + schema) if part)
        user = task.text
        if task.errors:
            # Previous failures help the model correct itself; bounded, cleaned summary
            # (never the raw body of a server error).
            user += "\n\nPrevious failed attempts:\n" + summarize_errors(task.errors)
        messages = [{"role": "system", "content": system}] if system else []
        messages.append({"role": "user", "content": user})
        return messages

    def _read(self, response: Any, cancelled: threading.Event) -> bytes:
        headers = getattr(response, "headers", None)
        length = headers.get("Content-Length") if headers is not None else None
        if length is not None and str(length).isdigit() and int(length) > self.max_response_bytes:
            raise _TooLarge
        read = getattr(response, "read1", None) or response.read
        chunks: list[bytes] = []
        size = 0
        while True:
            if cancelled.is_set():
                raise _Cancelled
            chunk = read(_CHUNK)
            if not chunk:
                return b"".join(chunks)
            size += len(chunk)
            if size > self.max_response_bytes:
                raise _TooLarge
            chunks.append(chunk)

    def _check_abandoned(self) -> None:
        """Refuse a new call while too many calls still run after their deadline."""
        with self._abandoned_lock:
            self._abandoned = {thread for thread in self._abandoned if thread.is_alive()}
            running = len(self._abandoned)
        if running >= self.max_abandoned_calls:
            raise NotExecuted(
                f"{running} call(s) to {self.base_url} are still running after their "
                f"deadline (max_abandoned_calls={self.max_abandoned_calls}): new call "
                "refused, nothing was sent"
            )

    def _send(self, request: urllib.request.Request, key: Secret | None) -> bytes:
        """Send the request and read the response within the total ``timeout`` deadline."""
        outcome: dict[str, Any] = {}
        cancelled = threading.Event()
        opened: list[Any] = []

        def work() -> None:
            try:
                with self._opener(request, timeout=self.timeout) as response:
                    opened.append(response)
                    outcome["body"] = self._read(response, cancelled)
            except BaseException as exc:  # noqa: BLE001 (re-raised in the calling thread)
                if isinstance(exc, urllib.error.HTTPError):
                    # 0.6.0 (T-RW): the error response holds the socket; only its status
                    # code is used, the body is never read.
                    with contextlib.suppress(Exception):
                        exc.close()
                outcome["error"] = exc

        worker = threading.Thread(target=work, name="petri-openai-call", daemon=True)
        worker.start()
        if self.timeout is None:
            worker.join()
        else:
            worker.join(self.timeout)
        if worker.is_alive():
            with self._abandoned_lock:
                self._abandoned.add(worker)
            cancelled.set()
            for response in opened:  # interrupts an ongoing read if possible
                with contextlib.suppress(Exception):
                    response.close()
            raise ExecutionError(
                f"total deadline exceeded ({self.timeout:g} s) waiting for {self.base_url}"
            )
        error = outcome.get("error")
        if error is None:
            return bytes(outcome["body"])
        if isinstance(error, _TooLarge):
            raise ExecutionError(
                f"response too large (more than {self.max_response_bytes} bytes) "
                f"from {self.base_url}"
            )
        if isinstance(error, urllib.error.HTTPError):
            raise ExecutionError(
                explain_http_error(
                    error.code, url=self.base_url, model=self.model, key_env=self._key_env_name()
                )
            )
        if _is_timeout(error):
            # The socket timeout can fire just as join() returns: same message as above.
            raise ExecutionError(
                f"total deadline exceeded ({self.timeout:g} s) waiting for {self.base_url}"
            )
        if isinstance(error, urllib.error.URLError | TimeoutError | OSError):
            reason = redact(str(getattr(error, "reason", error)), key)
            raise ExecutionError(f"unreachable server ({type(error).__name__}: {reason})")
        raise error

    def __call__(self, task: TaskView) -> Any:
        """One model call; returns the text or the validated ``output_type`` object."""
        # Key read before counting the call: a declared but absent variable raises a clear
        # error without sending anything (no anonymous request, no call counted).
        key = require_secret(self._api_key, self._api_key_env, self.model)
        self._check_abandoned()
        task.charge(1)
        payload: dict[str, Any] = {**self.settings, "model": self.model}
        payload["messages"] = self._messages(task)
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.max_tokens is not None:
            payload["max_tokens"] = self.max_tokens
        if self.json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {"Content-Type": "application/json", **self._headers}
        if key is not None:
            headers["Authorization"] = f"Bearer {key.reveal()}"
        if self.idempotency_header is not None:
            headers[self.idempotency_header] = _header_value(task.idempotency_key)
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        raw = self._send(request, key)
        try:
            body = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ExecutionError("server response is not JSON") from None

        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise ExecutionError("response without choices[0].message.content") from None
        if not isinstance(content, str):
            raise ExecutionError("non-text response content")
        if self.output_type is None:
            return content

        try:
            return self.output_type.model_validate_json(extract_json(content))
        except ExecutionError:
            raise
        except Exception as exc:  # noqa: BLE001 (pydantic.ValidationError, pydantic facultatif)
            errors = getattr(exc, "errors", None)
            detail = "; ".join(
                f"{'.'.join(str(p) for p in e.get('loc', ()))}: {e.get('msg', '')}"
                for e in (errors() if callable(errors) else [])
            )
            raise ExecutionError(
                f"output does not match {self.output_type.__name__}: {detail}"
            ) from None


def _header_value(key: str) -> str:
    """The key itself if it is a safe header value, else its SHA-256 (``sha256:<hex>``)."""
    if _HEADER_SAFE.match(key):
        return key
    return "sha256:" + hashlib.sha256(key.encode("utf-8")).hexdigest()


def _is_timeout(error: BaseException) -> bool:
    """True for a socket timeout, raw or wrapped in ``URLError``."""
    reason = getattr(error, "reason", None) if isinstance(error, urllib.error.URLError) else error
    return isinstance(reason, TimeoutError)
