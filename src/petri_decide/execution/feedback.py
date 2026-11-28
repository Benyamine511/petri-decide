"""Summary of the previous failures, sent back to the model on the next attempt.

Sending the failures back helps the model correct itself (non-conforming output,
missing field). But the raw message of a server error can contain the body of the HTTP
response, an internal URL, control characters or an arbitrarily long text: it must not
become part of the prompt. :func:`summarize_errors` keeps the **last 3** failures,
reduces a server error to "server error (HTTP 403)", removes URLs and control
characters, and truncates each line to 200 characters.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

__all__ = [
    "MAX_CHARS",
    "MAX_ERRORS",
    "summarize_error",
    "summarize_errors",
]

MAX_ERRORS = 3
MAX_CHARS = 200

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_URL = re.compile(r"https?://\S+", re.IGNORECASE)
_HTTP_STATUS = re.compile(r"(?:HTTP|status[_ ]code)[\s:=]*(\d{3})", re.IGNORECASE)
_SERVER_TYPES = re.compile(
    r"(ModelHTTPError|APIStatusError|APIError|HTTPError|APIConnectionError|"
    r"APITimeoutError|ConnectError|ReadTimeout|TimeoutException)"
)
_UNREACHABLE = re.compile(
    r"unreachable server|serveur injoignable|connection|connexion", re.IGNORECASE
)
_TIMEOUT = re.compile(
    r"total deadline exceeded|délai total dépassé|timed? ?out|timeout", re.IGNORECASE
)


def summarize_error(error: str) -> str:
    """A short, cleaned line for a failure (see the module)."""
    text = " ".join(_CONTROL.sub(" ", error).split())
    _, _, detail = text.partition(": ")  # drops "transition: "
    detail = detail or text
    status = _HTTP_STATUS.search(detail)
    if status:
        return f"server error (HTTP {status.group(1)})"
    if _SERVER_TYPES.search(detail) or detail.startswith(
        ("ExecutionError: unreachable server", "ExecutionError: serveur")
    ):
        if _TIMEOUT.search(detail):
            return "deadline exceeded while waiting for the server"
        if _UNREACHABLE.search(detail):
            return "unreachable server"
        return "server error"
    if detail.startswith(("ExecutionError: total deadline exceeded", "ExecutionError: délai")):
        return "deadline exceeded while waiting for the server"
    detail = _URL.sub("<url>", detail)
    if len(detail) > MAX_CHARS:
        detail = detail[: MAX_CHARS - 1].rstrip() + "…"
    return detail


def summarize_errors(errors: Sequence[str]) -> str:
    """``- ...`` lines summarizing the last failures (at most 3), for a prompt."""
    return "\n".join(f"- {summarize_error(e)}" for e in list(errors)[-MAX_ERRORS:])
