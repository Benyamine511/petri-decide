"""Common HTTP errors of model APIs, explained.

Used by both LLM executors: the message always starts with ``HTTP <code>`` (for logs and
the summary sent back to the model), followed by the probable cause and what to check.
It never contains a key or the response body.
"""

from __future__ import annotations

__all__ = [
    "explain_http_error",
]


def explain_http_error(
    status: int, *, url: str | None, model: str, key_env: str | None = None
) -> str:
    """Clear message for an error HTTP response from a model API."""
    where = f" from {url}" if url else ""
    head = f"HTTP {status}{where}"
    if key_env == "api_key":  # key passed directly, without a variable
        key = "the key passed in api_key"
    else:
        key = f"the variable {key_env}" if key_env else "the API key"
    if status == 401:
        if key_env is None:
            return (
                f"{head}: authentication required, no key sent; declare "
                "api_key_env (name of the variable that holds the key)"
            )
        return f"{head}: API key refused; check {key} (valid, not expired, for the right provider)"
    if status == 403:
        return (
            f"{head}: access denied; check {key}: invalid key (some providers, including "
            f"Scaleway, answer 403 rather than 401) or no rights on the model {model!r}"
        )
    if status == 404:
        return (
            f"{head}: model {model!r} or address not found; check model and base_url "
            "(often ending with /v1)"
        )
    if status in (400, 422):
        return (
            f"{head}: request refused; model {model!r} unknown to this server or setting "
            "not supported (temperature, max_tokens, settings, output_type)"
        )
    if status == 408:
        return f"{head}: the server gave up on the request (server-side timeout); retry"
    if status == 413:
        return f"{head}: request too large; shorten the text sent"
    if status == 429:
        return (
            f"{head}: quota or rate limit reached; wait, reduce the concurrency "
            "(--concurrency) or increase your quota with the provider"
        )
    if 500 <= status <= 599:
        return f"{head}: provider server error (temporary outage or overload); retry later"
    return head
