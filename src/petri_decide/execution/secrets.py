"""Secret handling of the executors.

Rules applied by the provided executors:

* a key never appears in ``repr``, error messages or the audit;
* ``api_key_env`` is read again **at every call** (rotation without restart);
* the model (LLM) never sees the key: it is only used for the HTTP header.

To go further (regulated sectors), give **no** key to the process: point ``base_url``
to a *credential broker* (for example Infisical Agent Vault or an agent gateway) that
injects the key on the way out. See ``docs/executors.md``.
"""

from __future__ import annotations

import os

from ..errors import ExecutionError

__all__ = [
    "Secret",
    "missing_key_error",
    "redact",
    "require_secret",
    "resolve_secret",
]


class Secret:
    """Secret value whose representation is always masked.

    Args:
        value: secret value; readable only through :meth:`reveal`.

    Example:
        >>> key = Secret("sk-123")
        >>> key, f"{key}"
        (Secret('***'), "Secret('***')")
        >>> key.reveal()
        'sk-123'
    """

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        if not value:
            raise ValueError("empty secret")
        self._value = value

    def reveal(self) -> str:
        """Clear value, to use only when building the request."""
        return self._value

    def __repr__(self) -> str:
        return "Secret('***')"

    __str__ = __repr__

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Secret) and other._value == self._value

    def __hash__(self) -> int:
        return hash(("Secret", self._value))


def resolve_secret(api_key: str | Secret | None, api_key_env: str | None) -> Secret | None:
    """Direct key, otherwise the environment variable read now, otherwise ``None``.

    Args:
        api_key: direct key (takes precedence).
        api_key_env: environment variable read otherwise; absent or empty: ``None``.
    """
    if isinstance(api_key, Secret):
        return api_key
    if api_key:
        return Secret(api_key)
    if api_key_env:
        value = os.environ.get(api_key_env)
        return Secret(value) if value else None
    return None


def missing_key_error(env: str, model: str) -> ExecutionError:
    """Error shared by the executors: ``api_key_env`` declared but absent or empty.

    The message names the variable, never a value, and states that no request was sent
    (no fallback key, no call counted).
    """
    return ExecutionError(
        f"environment variable {env} absent or empty: set it to the API key of the "
        f"model {model!r} (no request sent)"
    )


def require_secret(
    api_key: str | Secret | None, api_key_env: str | None, model: str
) -> Secret | None:
    """Like :func:`resolve_secret`, but requires the declared variable.

    A declared ``api_key_env`` that is absent or empty raises :func:`missing_key_error`
    instead of returning ``None``.
    """
    key = resolve_secret(api_key, api_key_env)
    if key is None and api_key_env and not api_key:
        raise missing_key_error(api_key_env, model)
    return key


def redact(text: str, *secrets: Secret | None) -> str:
    """Mask every occurrence of the secrets in ``text``."""
    for secret in secrets:
        if secret is not None:
            text = text.replace(secret.reveal(), "***")
    return text
