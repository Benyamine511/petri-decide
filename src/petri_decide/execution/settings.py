"""Réglages communs des exécutants LLM : validation et noms harmonisés.

Les deux exécutants fournis acceptent les **mêmes noms** : ``model``, ``base_url``,
``api_key`` / ``api_key_env``, ``instructions``, ``output_type``, ``temperature``,
``max_tokens``, ``timeout`` (échéance totale, 60 s par défaut) et ``settings``
(réglages supplémentaires). Les anciens noms restent acceptés comme alias :
``system`` (= ``instructions``), ``output_model`` (= ``output_type``) et, pour
``OpenAICompatible``, ``extra_body`` (= ``settings``).
"""

from __future__ import annotations

import math
from typing import Any


def check_generation_settings(temperature: object, max_tokens: object) -> None:
    """``ValueError`` claire si ``temperature`` ou ``max_tokens`` est invalide.

    ``None`` signifie « ne pas envoyer » (réglage du serveur) et est toujours accepté.
    """
    if temperature is not None and (
        isinstance(temperature, bool)
        or not isinstance(temperature, int | float)
        or not math.isfinite(temperature)
        or temperature < 0
    ):
        raise ValueError(f"temperature doit être un nombre >= 0 (reçu {temperature!r})")
    if max_tokens is not None and (
        isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1
    ):
        raise ValueError(f"max_tokens doit être un entier >= 1 (reçu {max_tokens!r})")


DEFAULT_TIMEOUT = 60.0
"""Échéance totale par défaut d'un appel d'exécutant LLM, en secondes."""


def check_timeout(timeout: object) -> float | None:
    """``timeout`` validé : nombre de secondes > 0, ou ``None`` (aucune échéance)."""
    if timeout is None:
        return None
    if isinstance(timeout, bool) or not isinstance(timeout, int | float) or not timeout > 0:
        raise ValueError(f"timeout doit être un nombre de secondes > 0, ou None (reçu {timeout!r})")
    return float(timeout)


def alias(name: str, value: Any, old_name: str, old_value: Any) -> Any:
    """Valeur d'un réglage donné sous son nom actuel ou sous son ancien nom (alias).

    Les deux à la fois : ``ValueError`` (ambigu).
    """
    if old_value is None:
        return value
    if value is not None:
        raise ValueError(f"{name} et {old_name} désignent le même réglage : n'en donnez qu'un")
    return old_value
