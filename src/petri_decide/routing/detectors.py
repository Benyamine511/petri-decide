"""Détecteurs : fonctions ``texte -> bool`` qui lèvent des drapeaux avant le routage.

Un drapeau peut interdire des routes (voir ``constraints``). Le détecteur ``pii``
fourni couvre les cas les plus fréquents par expressions régulières ; il vaut ce
que valent ces règles. En production, branchez votre propre détecteur (Presidio,
un modèle NER, etc.) via ``Orchestrator(detectors={"pii": mon_detecteur})``.
"""

from __future__ import annotations

import re
from collections.abc import Callable

Detector = Callable[[str], bool]

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# Téléphones : formats français (0X XX XX XX XX) et internationaux (+33 ...).
_PHONE = re.compile(
    r"(?<!\d)(?:\+\d{1,3}[\s.-]?)?(?:\(?0\)?[\s.-]?)?[1-9](?:[\s.-]?\d{2}){4}(?!\d)"
)
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){2,7}(?:\s?[A-Z0-9]{1,4})?\b")
_CARD_CANDIDATE = re.compile(r"(?<!\d)(?:\d[\s-]?){13,19}(?!\d)")


def _luhn_ok(digits: str) -> bool:
    """Contrôle de Luhn : écarte la plupart des suites de chiffres qui ne sont pas des cartes."""
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def detect_pii(text: str) -> bool:
    """Vrai si ``text`` semble contenir une donnée personnelle (e-mail, téléphone, IBAN, carte)."""
    if _EMAIL.search(text) or _PHONE.search(text) or _IBAN.search(text):
        return True
    for match in _CARD_CANDIDATE.finditer(text):
        digits = re.sub(r"\D", "", match.group())
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            return True
    return False


BUILTIN_DETECTORS: dict[str, Detector] = {"pii": detect_pii}
