"""Résumé des échecs précédents, renvoyé au modèle à la tentative suivante.

Renvoyer les échecs aide le modèle à se corriger (sortie non conforme, champ manquant).
Mais le message brut d'une erreur de serveur peut contenir le corps de la réponse HTTP,
une URL interne, des caractères de contrôle ou un texte arbitrairement long : il ne doit
pas devenir une partie du prompt. :func:`summarize_errors` garde les **3 derniers**
échecs, réduit une erreur de serveur à « erreur du serveur (HTTP 403) », retire URL et
caractères de contrôle, et tronque chaque ligne à 200 caractères.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

MAX_ERRORS = 3
MAX_CHARS = 200

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_URL = re.compile(r"https?://\S+", re.IGNORECASE)
_HTTP_STATUS = re.compile(r"(?:HTTP|status[_ ]code)[\s:=]*(\d{3})", re.IGNORECASE)
_SERVER_TYPES = re.compile(
    r"(ModelHTTPError|APIStatusError|APIError|HTTPError|APIConnectionError|"
    r"APITimeoutError|ConnectError|ReadTimeout|TimeoutException)"
)
_UNREACHABLE = re.compile(r"serveur injoignable|connection|connexion", re.IGNORECASE)
_TIMEOUT = re.compile(r"délai total dépassé|timed? ?out|timeout", re.IGNORECASE)


def summarize_error(error: str) -> str:
    """Une ligne courte et nettoyée pour un échec (voir le module)."""
    text = " ".join(_CONTROL.sub(" ", error).split())
    _, _, detail = text.partition(": ")  # retire « transition: »
    detail = detail or text
    status = _HTTP_STATUS.search(detail)
    if status:
        return f"erreur du serveur (HTTP {status.group(1)})"
    if _SERVER_TYPES.search(detail) or detail.startswith("ExecutionError: serveur"):
        if _TIMEOUT.search(detail):
            return "délai dépassé en attendant le serveur"
        if _UNREACHABLE.search(detail):
            return "serveur injoignable"
        return "erreur du serveur"
    if detail.startswith("ExecutionError: délai total dépassé"):
        return "délai dépassé en attendant le serveur"
    detail = _URL.sub("<url>", detail)
    if len(detail) > MAX_CHARS:
        detail = detail[: MAX_CHARS - 1].rstrip() + "…"
    return detail


def summarize_errors(errors: Sequence[str]) -> str:
    """Lignes ``- …`` résumant les derniers échecs (au plus 3), pour un prompt."""
    return "\n".join(f"- {summarize_error(e)}" for e in list(errors)[-MAX_ERRORS:])
