"""Common settings of the LLM executors: validation and harmonized names.

Both provided executors accept the **same names**: ``model``, ``base_url``,
``api_key`` / ``api_key_env``, ``instructions``, ``output_type``, ``temperature``,
``max_tokens``, ``timeout`` (total deadline, 60 s by default) and ``settings``
(additional settings). The old names are still accepted as aliases: ``system``
(= ``instructions``), ``output_model`` (= ``output_type``) and, for
``OpenAICompatible``, ``extra_body`` (= ``settings``).
"""

from __future__ import annotations

import math
from typing import TypeVar
from urllib.parse import urlparse

__all__ = [
    "DEFAULT_TIMEOUT",
    "LOCAL_HOSTS",
    "alias",
    "check_base_url",
    "check_generation_settings",
    "check_timeout",
]

_T = TypeVar("_T")


def check_generation_settings(temperature: object, max_tokens: object) -> None:
    """Clear ``ValueError`` if ``temperature`` or ``max_tokens`` is invalid.

    ``None`` means "do not send" (server setting) and is always accepted.
    """
    if temperature is not None and (
        isinstance(temperature, bool)
        or not isinstance(temperature, int | float)
        or not math.isfinite(temperature)
        or temperature < 0
    ):
        raise ValueError(f"temperature must be a number >= 0 (got {temperature!r})")
    if max_tokens is not None and (
        isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1
    ):
        raise ValueError(f"max_tokens must be an integer >= 1 (got {max_tokens!r})")


DEFAULT_TIMEOUT = 60.0
"""Default total deadline of an LLM executor call, in seconds."""


def check_timeout(timeout: object) -> float | None:
    """Validated ``timeout``: a number of seconds > 0, or ``None`` (no deadline)."""
    if timeout is None:
        return None
    if isinstance(timeout, bool) or not isinstance(timeout, int | float) or not timeout > 0:
        raise ValueError(f"timeout must be a number of seconds > 0, or None (got {timeout!r})")
    return float(timeout)


def alias(name: str, value: _T | None, old_name: str, old_value: _T | None) -> _T | None:
    """Value of a setting given under its current name or its old name (alias).

    Both at once: ``ValueError`` (ambiguous).
    """
    if old_value is None:
        return value
    if value is not None:
        raise ValueError(f"{name} and {old_name} designate the same setting: give only one")
    return old_value


LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})
"""Hosts reached in plain HTTP without ``allow_insecure_http`` (loopback)."""


def check_base_url(base_url: object, allow_insecure_http: bool = False) -> str:
    """Validate the address of an LLM server (0.6.0, SecOps F4).

    Only ``http`` and ``https`` are accepted (no ``file:``, no ``ftp:``), with a host.
    Plain ``http`` to a host other than the loopback sends the key and the prompts in
    clear: refused unless ``allow_insecure_http=True`` (trusted local network).

    Raises:
        ValueError: with a message that names ``base_url``.
    """
    if not isinstance(base_url, str):
        raise ValueError("base_url: text expected")
    parsed = urlparse(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(
            f"base_url {base_url!r}: http(s)://host[:port]/... expected (scheme "
            f"{parsed.scheme or 'missing'!r} refused)"
        )
    host = parsed.hostname.lower()
    local = host in LOCAL_HOSTS or host.startswith("127.")
    if parsed.scheme == "http" and not local and not allow_insecure_http:
        raise ValueError(
            f"base_url {base_url!r}: plain http to a remote host sends the API key and the "
            "prompts in clear; use https, or allow_insecure_http=True for a trusted local "
            "network"
        )
    return base_url
