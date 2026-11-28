"""Detectors: ``text -> bool`` functions that raise flags before routing.

A flag can forbid routes (see ``constraints``). The provided ``pii`` detector covers the
most frequent cases with regular expressions **and checksums**; it is only as good as
these rules. In production, add the built-in ``gliner-entities`` detector
(:mod:`petri_decide.routing.entities`) or plug in your own detector (Presidio, an NER
model, etc.) through ``Orchestrator(detectors={"pii": f})``.

Found by ``detect_pii``:

* e-mails, including obfuscated ones: ``jean (at) exemple.fr``,
  ``jean[at]exemple[dot]fr``, ``jean arobase exemple point fr``;
* French phone numbers (``06 12 34 56 78``, ``06.12.34.56.78``, ``+33 (0)6...``,
  ``0033 6...``) and international ones in the ``+code`` or ``00code`` format (8 to 15
  digits);
* IBAN, upper or lower case, grouped or not, **validated by the mod 97 check digits**;
* French social security number (NIR, 15 digits, Corsica 2A/2B), **validated by its
  key**;
* bank cards (13 to 19 digits, **validated by Luhn**; a grouped SIRET
  ``123 456 789 01234`` is not taken for a card).

* street addresses (``12 rue de la Paix``, ``3 bis avenue Foch``...) and dates of birth
  introduced by ``né le``, ``née le``, ``date de naissance``, ``DOB`` or ``born on``
  (0.5.1).

**Normalization (0.5.1).** The rules are applied to the raw text **and** to normalized
variants, so that a copy-paste or a deliberate disguise does not hide a format the
module covers: Unicode NFKC (full-width characters), removal of invisible characters
(zero-width spaces, soft hyphens, bidi marks), non-ASCII decimal digits (Arabic-Indic...)
turned into ASCII, ideographic full stops, HTML entities (``&#64;``) and URL encoding
(``%40``) decoded, runs of spaces collapsed, ``/``, ``_`` and ``.`` separators between
digits or letters, connector words between digit groups (``06 12 34 puis 56 78``),
French numbers written in words (``zéro six, douze...``) and base64 chunks (decoded once).
See :func:`normalize_for_detection` and :func:`detection_variants`.

Not found (known limits): names alone, cities alone, numbers written in words in another
language than French, and formats split or reworded in a way that needs understanding
the meaning (use ``gliner-entities`` or your own NER detector for them).
"""

from __future__ import annotations

import base64
import binascii
import html
import re
import unicodedata
import urllib.parse
from collections.abc import Callable, Iterator

__all__ = [
    "BUILTIN_DETECTORS",
    "Detector",
    "detect_pii",
    "detection_variants",
    "iban_ok",
    "nir_ok",
    "normalize_for_detection",
]

Detector = Callable[[str], bool]

_AT = r"(?:\s*@\s*|\s*[\(\[\{<]\s*(?:at|arobase|@)\s*[\)\]\}>]\s*|\s+(?:at|arobase)\s+)"
_DOT = r"(?:\.|\s*[\(\[\{<]\s*(?:dot|point)\s*[\)\]\}>]\s*|\s+(?:dot|point)\s+)"
# The look-behind anchors the local part on a token boundary: without it, every start
# position re-scanned the rest of the text (quadratic, 12 s for 20,000 characters, 0.5.0).
_EMAIL = re.compile(
    rf"(?<![\w.+-])[\w.+-]+(?:@|{_AT})[\w-]+(?:{_DOT}[\w-]+)*{_DOT}[a-z]{{2,24}}\b",
    re.IGNORECASE,
)
# "jean chez exemple point fr": only with a common top-level domain (``chez`` is an
# everyday French word).
_EMAIL_CHEZ = re.compile(
    rf"(?<![\w.+-])[\w.+-]+\s+chez\s+[\w-]+(?:{_DOT}[\w-]+)*{_DOT}"
    r"(?:fr|com|net|org|eu|io|be|ch|de|uk|es|it|ca|lu|info|biz|me|co)\b",
    re.IGNORECASE,
)

# French phone numbers: 0X XX XX XX XX (space, dot or dash separators), +33 / 0033.
_PHONE_FR = re.compile(
    r"(?<![\d+])(?:(?:\+|00)33[\s.-]?(?:\(0\)[\s.-]?)?|0)[1-9](?:[\s.-]?\d{2}){4}(?!\d)"
)
# International: +code (8 to 15 digits) or 00code followed by a separator
# (9 to 15 digits after 00; "006 084" is not an international number).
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

_STREET = re.compile(
    r"(?<![\w,.])\d{1,4}(?:\s?(?:bis|ter|b|t))?,?\s+(?:rue|avenue|av\.|boulevard|bd|"
    r"place|allée|allee|impasse|chemin|route|quai|cours|square|passage|sentier|résidence|"
    r"lotissement|faubourg|rond-point|street|st\.|road|rd\.|lane)\s+\w",
    re.IGNORECASE,
)
_BIRTH_DATE = re.compile(
    r"\b(?:née?|date\s+de\s+naissance|dob|born(?:\s+on)?)\s*(?:le|:)?\s*"
    r"\d{1,2}\s*[/.\- ]\s*\d{1,2}\s*[/.\- ]\s*\d{2,4}\b",
    re.IGNORECASE,
)

_CARD_CANDIDATE = re.compile(r"(?<!\d)(?:\d[\s-]?){13,19}(?!\d)")
_SIRET_GROUPED = re.compile(r"^\d{3}[\s-]\d{3}[\s-]\d{3}[\s-]\d{5}$")


def _luhn_ok(digits: str) -> bool:
    """Luhn check: rules out most digit sequences that are not cards."""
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
    """True if ``candidate`` (spaces and dashes allowed) is an IBAN with valid mod 97 digits."""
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
        cuts: list[int] = []  # possible lengths (end of a group followed by a boundary)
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
            lengths = lengths[-1:]  # country not listed: the whole block only
        if any(iban_ok("".join(compact[:n])) for n in lengths):
            return True
    return False


def nir_ok(match: re.Match[str]) -> bool:
    """True if the captured NIR has a valid key (97 - number mod 97)."""
    sex, year, month, department, commune, order, key = match.groups()
    department = department.upper()
    number = f"{sex}{year}{month}{department}{commune}{order}"
    number = number.replace("2A", "19", 1) if department == "2A" else number
    number = number.replace("2B", "18", 1) if department == "2B" else number
    return 97 - int(number) % 97 == int(key)


def _digits_count(text: str) -> int:
    return sum(char.isdigit() for char in text)


def _has_phone(text: str) -> bool:
    """French or international phone number in ``text`` as is."""
    if _PHONE_FR.search(text):
        return True
    for match in _PHONE_INTL.finditer(text):
        number = match.group()
        count = _digits_count(number) - (2 if number.startswith("00") else 0)
        if (9 if number.startswith("00") else 8) <= count <= 15:
            return True
    return False


def _detect_raw(text: str) -> bool:
    """The rules, on ``text`` as is (no normalization)."""
    if _EMAIL.search(text) or _EMAIL_CHEZ.search(text) or _has_phone(text):
        return True
    if _STREET.search(text) or _BIRTH_DATE.search(text):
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


# -- normalization (0.5.1) -------------------------------------------------------------

_INVISIBLE = re.compile(
    "[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f"
    "\u202a-\u202e\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff]"
)
_FULL_STOPS = str.maketrans({"\u3002": ".", "\uff61": ".", "\u2024": ".", "\ufe52": "."})
_SPACES = re.compile(r"\s{2,}")
_SEPARATORS = re.compile(r"(?<=[^\W_])[._/]+(?=[^\W_])")
_CONNECTORS = re.compile(
    r"(?<=\d)\s*(?:,|\s(?:puis|et|ensuite|then|and|ou|or))\s+(?=\d)", re.IGNORECASE
)
_BASE64 = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{16,}={0,2}")
_MAX_DECODE_ROUNDS = 3

_UNITS = {
    "zéro": 0, "zero": 0, "un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4,
    "cinq": 5, "six": 6, "sept": 7, "huit": 8, "neuf": 9, "dix": 10, "onze": 11,
    "douze": 12, "treize": 13, "quatorze": 14, "quinze": 15, "seize": 16,
}  # fmt: skip
_TENS = {"vingt": 20, "vingts": 20, "trente": 30, "quarante": 40, "cinquante": 50, "soixante": 60}
_WORD = r"\b(?:" + "|".join(sorted([*_UNITS, *_TENS, "et"], key=len, reverse=True)) + r")\b"
_NUMBER_WORDS = re.compile(rf"{_WORD}(?:[\s,;.-]+{_WORD})+", re.IGNORECASE)


def _words_to_digits(words: list[str]) -> str:
    """French number words (0 to 99, one number after another) as a digit string.

    ``["zéro", "six", "douze"]`` → ``"0612"``; ``soixante-dix-huit`` → ``"78"``;
    ``quatre-vingt-douze`` → ``"92"``.
    """
    digits: list[str] = []
    current: int | None = None

    def flush() -> None:
        nonlocal current
        if current is not None:
            digits.append(str(current))
            current = None

    index = 0
    while index < len(words):
        word = words[index]
        following = words[index + 1] if index + 1 < len(words) else ""
        if word == "et":
            index += 1
            continue
        if word == "quatre" and following in ("vingt", "vingts"):
            flush()
            current = 80
            index += 2
            continue
        if word in _TENS:
            flush()
            current = _TENS[word]
        elif current is not None and current % 10 == 0 and current >= 20:
            value = _UNITS[word]
            limit = 19 if current in (60, 80) else 9
            if 1 <= value <= limit:
                current += value
            else:
                flush()
                current = value
        else:
            flush()
            current = _UNITS[word]
            if current == 0:
                flush()
        index += 1
    flush()
    return "".join(digits)


def _spelled_numbers(text: str) -> str:
    """``text`` with the runs of French number words replaced by their digits."""

    def replace(match: re.Match[str]) -> str:
        words = [w.lower() for w in re.findall(r"[^\W\d_]+", match.group())]
        return _words_to_digits(words)

    return _NUMBER_WORDS.sub(replace, text)


def _ascii_digits(text: str) -> str:
    return "".join(
        str(unicodedata.decimal(char)) if not char.isascii() and char.isdecimal() else char
        for char in text
    )


def normalize_for_detection(text: str) -> str:
    """Canonical form of ``text`` for the rules (see the module).

    NFKC, invisible characters removed, ideographic full stops and non-ASCII digits made
    ASCII, HTML entities and URL encoding decoded (a few rounds, for double encodings).

    >>> normalize_for_detection("jean\uff20exemple\u3002fr \u0660\u0666 %40 &#64;")
    'jean@exemple.fr 06 @ @'
    """
    normalized = unicodedata.normalize("NFKC", text)
    for _ in range(_MAX_DECODE_ROUNDS):
        decoded = urllib.parse.unquote(html.unescape(normalized))
        if decoded == normalized:
            break
        normalized = unicodedata.normalize("NFKC", decoded)
    normalized = _INVISIBLE.sub("", normalized).translate(_FULL_STOPS)
    return _ascii_digits(normalized)


def _decoded_chunks(text: str) -> Iterator[str]:
    """Base64 (standard or URL-safe) chunks of ``text`` that decode to UTF-8 text."""
    for chunk in _BASE64.findall(text):
        standard = chunk.replace("-", "+").replace("_", "/").rstrip("=")
        standard += "=" * (-len(standard) % 4)
        try:
            yield base64.b64decode(standard, validate=True).decode("utf-8")
        except (binascii.Error, ValueError):  # UnicodeDecodeError is a ValueError
            continue


def _separated(normalized: str) -> str:
    """Runs of spaces collapsed, ``.``/``_``/``/`` between letters or digits made spaces."""
    return _SPACES.sub(" ", _SEPARATORS.sub(" ", _SPACES.sub(" ", normalized)))


def detection_variants(text: str) -> Iterator[str]:
    """Normalized variants of ``text`` checked by :func:`detect_pii` (raw text excluded)."""
    normalized = normalize_for_detection(text)
    yield normalized
    yield _SPACES.sub(" ", normalized)
    yield _separated(normalized)
    for decoded in _decoded_chunks(normalized):
        inner = normalize_for_detection(decoded)
        yield inner
        yield _separated(inner)


def detect_pii(text: str) -> bool:
    """True if ``text`` seems to contain personal data (see the module).

    The rules are applied to the raw text, then to its normalized variants
    (:func:`detection_variants`).

    Example:
        >>> detect_pii("Écrivez-moi à jean@exemple.fr"), detect_pii("Bonjour")
        (True, False)
        >>> detect_pii("jean.dupont\uff20exemple.fr"), detect_pii("06/12/34/56/78")
        (True, True)
    """
    if _detect_raw(text):
        return True
    if any(_detect_raw(variant) for variant in dict.fromkeys(detection_variants(text))):
        return True
    # Phone numbers only (joining digit groups is too loose for cards and IBANs): groups
    # split by connector words, and French numbers written in words.
    separated = _separated(normalize_for_detection(text))
    joined = _CONNECTORS.sub(" ", separated)
    spelled = _CONNECTORS.sub(" ", _SPACES.sub(" ", _spelled_numbers(separated)))
    return _has_phone(joined) or _has_phone(spelled)


BUILTIN_DETECTORS: dict[str, Detector] = {"pii": detect_pii}
