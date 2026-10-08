"""Erreurs HTTP courantes des API de modèles, traduites et expliquées (en français).

Utilisé par les deux exécutants LLM : le message commence toujours par ``HTTP <code>``
(pour les journaux et le résumé renvoyé au modèle), suivi de la cause probable et de
ce qu'il faut vérifier. Il ne contient jamais de clé ni le corps de la réponse.
"""

from __future__ import annotations


def explain_http_error(
    status: int, *, url: str | None, model: str, key_env: str | None = None
) -> str:
    """Message clair pour une réponse HTTP en erreur d'une API de modèle."""
    where = f" depuis {url}" if url else ""
    head = f"HTTP {status}{where}"
    if key_env == "api_key":  # clé passée directement, sans variable
        key = "la clé passée en api_key"
    else:
        key = f"la variable {key_env}" if key_env else "la clé d'API"
    if status == 401:
        if key_env is None:
            return (
                f"{head} : authentification requise, aucune clé envoyée ; déclarez "
                "api_key_env (nom de la variable qui contient la clé)"
            )
        return (
            f"{head} : clé d'API refusée ; vérifiez {key} (clé valide, non expirée, du bon "
            "fournisseur)"
        )
    if status == 403:
        return (
            f"{head} : accès refusé ; vérifiez {key} : clé invalide (certains fournisseurs, "
            f"dont Scaleway, répondent 403 plutôt que 401) ou sans droits sur le modèle {model!r}"
        )
    if status == 404:
        return (
            f"{head} : modèle {model!r} ou adresse introuvable ; vérifiez model et base_url "
            "(souvent terminée par /v1)"
        )
    if status in (400, 422):
        return (
            f"{head} : requête refusée ; modèle {model!r} inconnu de ce serveur ou réglage "
            "non pris en charge (temperature, max_tokens, settings, output_type)"
        )
    if status == 408:
        return f"{head} : le serveur a abandonné la requête (délai côté serveur) ; réessayez"
    if status == 413:
        return f"{head} : requête trop volumineuse ; raccourcissez le texte envoyé"
    if status == 429:
        return (
            f"{head} : quota ou limite de débit atteint ; patientez, réduisez la concurrence "
            "(--concurrency) ou augmentez votre quota chez le fournisseur"
        )
    if 500 <= status <= 599:
        return (
            f"{head} : erreur du serveur du fournisseur (panne ou surcharge temporaire) ; "
            "réessayez plus tard"
        )
    return head
