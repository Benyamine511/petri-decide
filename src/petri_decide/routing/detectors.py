"""Détecteurs : fonctions ``texte -> bool`` qui lèvent des drapeaux avant le routage.

Un drapeau peut interdire des routes (voir ``constraints``). Le détecteur ``pii``
fourni couvre les cas les plus fréquents par expressions régulières **et sommes de
contrôle** ; il vaut ce que valent ces règles. En production, branchez votre propre
détecteur (Presidio, un modèle NER, etc.) via ``Orchestrator(detectors={"pii": f})``.

Repéré par ``detect_pii`` :

* e-mails, y compris masqués : ``jean (at) exemple.fr``, ``jean[at]exemple[dot]fr``,
  ``jean arobase exemple point fr`` ;
* téléphones français (``06 12 34 56 78``, ``06.12.34.56.78``, ``+33 (0)6…``,
  ``0033 6…``) et internationaux au format ``+indicatif`` ou ``00indicatif`` (8 à 15
  chiffres) ;
* IBAN, majuscules ou minuscules, groupés ou non, **validés par la clé mod 97** ;
* numéro de sécurité sociale français (NIR, 15 chiffres, Corse 2A/2B), **validé par sa
  clé** ;
* cartes bancaires (13 à 19 chiffres, **validées par Luhn** ; un SIRET groupé
  ``123 456 789 01234`` n'est pas pris pour une carte).

Non repéré (limites connues) : noms, adresses postales, dates de naissance, numéros
écrits en lettres (« zéro six… »), formats rares ou volontairement brouillés.
"""

from __future__ import annotations

import re
from collections.abc import Callable

Detector = Callable[[str], bool]

_AT = r"(?:\s*@\s*|\s*[\(\[\{<]\s*(?:at|arobase|@)\s*[\)\]\}>]\s*|\s+(?:at|arobase)\s+)"
_DOT = r"(?:\.|\s*[\(\[\{<]\s*(?:dot|point)\s*[\)\]\}>]\s*|\s+(?:dot|point)\s+)"
_EMAIL = re.compile(
    rf"[\w.+-]+(?:@|{_AT})[\w-]+(?:{_DOT}[\w-]+)*{_DOT}[a-z]{{2,24}}\b", re.IGNORECASE
)

# Téléphones français : 0X XX XX XX XX (séparateurs espace, point, tiret), +33 / 0033.
_PHONE_FR = re.compile(
    r"(?<![\d+])(?:(?:\+|00)33[\s.-]?(?:\(0\)[\s.-]?)?|0)[1-9](?:[\s.-]?\d{2}){4}(?!\d)"
)
# International : +indicatif (8 à 15 chiffres) ou 00indicatif suivi d'un séparateur
# (9 à 15 chiffres après 00 ; « 006 084 » n'est pas un numéro international).
_PHONE_INTL = re.compile(
    r"(?<![\w+])(?:\+[1-9]\d{0,2}|00[1-9]\d{0,2}[\s.-])(?:[\s.-]?\(?\d{1,5}\)?){2,6}(?!\d)"
)

_IBAN_START = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{2}\d{2}")
_IBAN_LENGTHS = {
    "AD": 24, "AT": 20, "BE": 16, "CH": 21, "CY": 28, "CZ": 24, "DE": 22, "DK": 18,
    "EE": 20, "ES": 24, "FI": 18, "FR": 27, "GB": 22, "GR": 27, "HR": 21, "HU": 28,
    "IE": 22, "IS": 26, "IT": 27, "LI": 21, "LT": 20, "LU": 20, "LV": 21, "MA": 28,
    "MC": 27, "MT": 31, "NL": 18, "NO": 15, "PL": 28, "PT": 25, "RO": 24, "SE": 24,
    "SI": 19, "SK": 24, "SM": 27, "TN": 24,
}  # fmt: skip

_NIR = re.compile(
    r"(?<![\dA-Za-z])([1-478])[\s.-]?(\d{2})[\s.-]?(0[1-9]|1[0-2]|[2-9]\d)[\s.-]?"
    r"(\d{2}|2[ABab])[\s.-]?(\d{3})[\s.-]?(\d{3})[\s.-]?(\d{2})(?![\dA-Za-z])"
)

_CARD_CANDIDATE = re.compile(r"(?<!\d)(?:\d[\s-]?){13,19}(?!\d)")
_SIRET_GROUPED = re.compile(r"^\d{3}[\s-]\d{3}[\s-]\d{3}[\s-]\d{5}$")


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


def iban_ok(candidate: str) -> bool:
    """Vrai si ``candidate`` (espaces et tirets permis) est un IBAN à clé mod 97 valide."""
    compact = re.sub(r"[\s-]", "", candidate).upper()
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", compact):
        return False
    expected = _IBAN_LENGTHS.get(compact[:2])
    if expected is not None and len(compact) != expected:
        return False
    rearranged = compact[4:] + compact[:4]
    return int("".join(str(int(char, 36)) for char in rearranged)) % 97 == 1


def _contains_iban(text: str) -> bool:
    for start in _IBAN_START.finditer(text):
        position = start.start()
        compact: list[str] = []
        cuts: list[int] = []  # longueurs possibles (fin de groupe suivie d'une frontière)
        index = position
        while index < len(text) and len(compact) < 34:
            char = text[index]
            if char.isalnum() and char.isascii():
                compact.append(char)
                index += 1
                following = text[index] if index < len(text) else " "
                if not (following.isalnum() and following.isascii()):
                    cuts.append(len(compact))
            elif char in " -" and compact and index + 1 < len(text) and text[index + 1].isalnum():
                index += 1
            else:
                break
        country = "".join(compact[:2]).upper()
        expected = _IBAN_LENGTHS.get(country)
        lengths = [n for n in cuts if n >= 15 and (expected is None or n == expected)]
        if expected is None:
            lengths = lengths[-1:]  # pays non listé : le bloc entier seulement
        if any(iban_ok("".join(compact[:n])) for n in lengths):
            return True
    return False


def nir_ok(match: re.Match[str]) -> bool:
    """Vrai si le NIR capturé a une clé valide (97 - numéro mod 97)."""
    sex, year, month, department, commune, order, key = match.groups()
    department = department.upper()
    number = f"{sex}{year}{month}{department}{commune}{order}"
    number = number.replace("2A", "19", 1) if department == "2A" else number
    number = number.replace("2B", "18", 1) if department == "2B" else number
    return 97 - int(number) % 97 == int(key)


def _digits_count(text: str) -> int:
    return sum(char.isdigit() for char in text)


def detect_pii(text: str) -> bool:
    """Vrai si ``text`` semble contenir une donnée personnelle (voir le module).

    Example:
        >>> detect_pii("Écrivez-moi à jean@exemple.fr"), detect_pii("Bonjour")
        (True, False)
    """
    if _EMAIL.search(text) or _PHONE_FR.search(text):
        return True
    for match in _PHONE_INTL.finditer(text):
        number = match.group()
        count = _digits_count(number) - (2 if number.startswith("00") else 0)
        if (9 if number.startswith("00") else 8) <= count <= 15:
            return True
    if any(nir_ok(match) for match in _NIR.finditer(text)):
        return True
    if _contains_iban(text):
        return True
    for match in _CARD_CANDIDATE.finditer(text):
        candidate = match.group().strip(" -")
        digits = re.sub(r"\D", "", candidate)
        if _SIRET_GROUPED.match(candidate):
            continue
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            return True
    return False


BUILTIN_DETECTORS: dict[str, Detector] = {"pii": detect_pii}
