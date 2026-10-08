"""Gestion des secrets des exécutants.

Règles appliquées par les exécutants fournis :

* une clé n'apparaît jamais dans ``repr``, les messages d'erreur ou l'audit ;
* ``api_key_env`` est relu **à chaque appel** (rotation sans redémarrage) ;
* le modèle (LLM) ne voit jamais la clé : elle ne sert qu'à l'en-tête HTTP.

Pour aller plus loin (secteurs régulés), ne donnez **aucune** clé au processus :
pointez ``base_url`` vers un *credential broker* (par exemple Infisical Agent Vault
ou une passerelle d'agents) qui injecte la clé à la sortie. Voir ``docs/executors.md``.
"""

from __future__ import annotations

import os

from ..errors import ExecutionError


class Secret:
    """Valeur secrète dont la représentation est toujours masquée.

    Args:
        value: valeur secrète ; lisible seulement par :meth:`reveal`.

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
            raise ValueError("secret vide")
        self._value = value

    def reveal(self) -> str:
        """Valeur en clair, à n'utiliser qu'au moment de construire la requête."""
        return self._value

    def __repr__(self) -> str:
        return "Secret('***')"

    __str__ = __repr__

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Secret) and other._value == self._value

    def __hash__(self) -> int:
        return hash(("Secret", self._value))


def resolve_secret(api_key: str | Secret | None, api_key_env: str | None) -> Secret | None:
    """Clé directe, sinon variable d'environnement lue maintenant, sinon ``None``.

    Args:
        api_key: clé directe (prioritaire).
        api_key_env: variable d'environnement lue sinon ; absente ou vide : ``None``.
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
    """Erreur commune aux exécutants : ``api_key_env`` déclarée mais absente ou vide.

    Le message nomme la variable, jamais une valeur, et précise qu'aucune requête n'est
    partie (aucune clé de remplacement, aucun appel compté).
    """
    return ExecutionError(
        f"variable d'environnement {env} absente ou vide : définissez-la avec la clé "
        f"d'API du modèle {model!r} (aucune requête envoyée)"
    )


def require_secret(
    api_key: str | Secret | None, api_key_env: str | None, model: str
) -> Secret | None:
    """Comme :func:`resolve_secret`, mais exige la variable déclarée.

    Une ``api_key_env`` déclarée et absente ou vide lève :func:`missing_key_error` au lieu
    de renvoyer ``None``.
    """
    key = resolve_secret(api_key, api_key_env)
    if key is None and api_key_env and not api_key:
        raise missing_key_error(api_key_env, model)
    return key


def redact(text: str, *secrets: Secret | None) -> str:
    """Masque toute occurrence des secrets dans ``text``."""
    for secret in secrets:
        if secret is not None:
            text = text.replace(secret.reveal(), "***")
    return text
