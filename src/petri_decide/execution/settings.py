"""Validation commune des réglages de génération des exécutants LLM."""

from __future__ import annotations

import math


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
