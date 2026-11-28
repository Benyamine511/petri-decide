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

* street addresses (``12 rue de la Paix``, ``12 r. de la Paix``, ``3 bis avenue Foch``,
  ``221 Baker Street``; types that are everyday words, such as ``place`` or ``cours``,
  need a capitalized name) and dates of birth introduced by ``né le``, ``née le``,
  ``date de naissance``, ``date of birth``, ``DOB`` or ``born on``, in digits or with the
  month in words (0.5.1).

**Normalization (0.5.1).** The rules are applied to the raw text **and** to normalized
variants, so that a copy-paste or a disguise does not hide a format the module covers:
Unicode NFKC, every invisible format character removed (Unicode category Cf: zero-width
spaces, soft hyphens, bidi marks, TAG characters), blank-looking characters made spaces,
digits of any script or drawn in a circle made ASCII, letters drawn as an ``@``
(``ⓐ``), ideographic full stops, HTML entities, URL encoding, ``\u0040``-style and
quoted-printable escapes decoded, base64 chunks decoded (two levels), runs of spaces
collapsed, words written one character at a time joined, the letter O typed for a zero,
French and English numbers written in words.

**Grouped numbers.** A phone or card number cut into groups by **any** separator
(``06|12|34|56|78``, ``(06)(12)(34)(56)(78)``, ``061 234 567 8``, ``06 12 34 suivi de 56
78``, ``4111 puis 1111 puis 1111 puis 1111``) is found when the grouping looks like a
number written for a person: groups of one length, at most one gap made of words for a
phone, no list separator (``01, 02, 03, 04 et 05``, a date followed by a time) and no
constant progression. See :func:`detection_variants`.

Not found (known limits): names alone, cities alone, other encodings (hexadecimal,
base32, ROT13, reversed text), numbers written in words in another language than French
or English, identifiers without checksum or fixed format (passport, driving licence,
licence plate, IP address), and anything that needs understanding the meaning (use
``gliner-entities`` or your own NER detector for them).
"""

from __future__ import annotations

import base64
import binascii
import html
import itertools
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

_AT = (
    r"(?:\s*@\s*|\s*[\(\[\{<]\s*(?:at|arobase|arrobase|chez|@)\s*[\)\]\}>]\s*"
    r"|\s+(?:at[\s-]sign|at|arobase|arrobase)\s+)"
)
_DOT = r"(?:\.|\s*[\(\[\{<]\s*(?:dot|point)\s*[\)\]\}>]\s*|\s+(?:dot|point)\s+)"
# The look-behind anchors the local part on a token boundary: without it, every start
# position re-scanned the rest of the text (quadratic, 12 s for 20,000 characters, 0.5.0).
_EMAIL = re.compile(
    rf"(?<![\w.+-])[\w.+-]+(?:@|{_AT})[\w-]+(?:{_DOT}[\w-]+)*{_DOT}[a-z]{{2,24}}\b",
    re.IGNORECASE,
)
# "jean chez exemple point fr": with a common top-level domain (``chez`` is an everyday
# French word), or with any domain when the local part looks like an address (``.``,
# ``_`` or a digit in it: "jean.dupont chez exemple point bzh").
_EMAIL_CHEZ = re.compile(
    rf"(?<![\w.+-])[\w.+-]+\s+chez\s+[\w-]+(?:{_DOT}[\w-]+)*{_DOT}"
    r"(?:fr|com|net|org|eu|io|be|ch|de|uk|es|it|ca|lu|info|biz|me|co)\b",
    re.IGNORECASE,
)
_EMAIL_CHEZ_ANY = re.compile(
    rf"(?<![\w.+-])([\w.+-]++)\s+chez\s+[\w-]+(?:{_DOT}[\w-]+)*{_DOT}[a-z]{{2,24}}\b",
    re.IGNORECASE,
)
_ADDRESS_LIKE_LOCAL = re.compile(r"[._\d]")
# "git@github.com:org/repo.git" is an SSH remote, not a person's address.
_SSH_USERS = frozenset({"git", "hg", "svn"})

# French phone numbers: 0X XX XX XX XX with **one** separator used throughout (space, dot
# or dash, or none), +33 / 0033. Mixed separators ("09 16 20 25 16" cut out of a date
# and a time) are left to the grouped-number rule below, which checks the grouping.
_PHONE_FR = re.compile(
    r"(?<![\d+])(?:(?:\+|00)33[\s.-]?(?:\(0\)[\s.-]?)?|0)[1-9]([\s.-]?)\d{2}(?:\1\d{2}){3}(?!\d)"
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

# Street addresses: a number, a street type, then a name. Types that are also everyday
# words ("3 cours de formation", "4 place settings", "1 square mile") need a capitalized
# name; English street names come before the type ("221 Baker Street").
_ARTICLES = r"(?:(?i:de\s+la|de\s+l'|du|des|de|la|le|les|l'|d')\s*)"
_NUMBER = r"(?<![\w,.])\d{1,4}(?:\s?(?i:bis|ter|b|t))?,?\s+"
_CAPITAL = r"[A-ZÀ-ÖØ-Þ]"
_STREET = re.compile(
    rf"{_NUMBER}(?i:rue|r\.|avenue|av\.|boulevard|bd|allée|allee|impasse|quai|faubourg|fbg|"
    rf"rond-point|lotissement|résidence|residence)\s+(?:{_ARTICLES}{{1,2}}[^\W\d_]|{_CAPITAL})"
    rf"|{_NUMBER}(?i:place|cours|square|passage|sentier|chemin|route|voie)\s+"
    rf"{_ARTICLES}{{0,2}}{_CAPITAL}"
    r"|(?<![\w,.])\d{1,5}[A-Za-z]?\s+(?:[A-Z][a-z]+\s+){1,3}"
    r"(?:Street|St\.|Road|Rd\.|Lane|Ln\.|Avenue|Ave\.|Boulevard|Blvd\.|Drive|Dr\.|Way|Court)"
    r"(?![\w])"
)
_MONTHS = (
    r"(?:janvier|février|fevrier|mars|avril|mai|juin|juillet|août|aout|septembre|octobre|"
    r"novembre|décembre|decembre|january|february|march|april|may|june|july|august|"
    r"september|october|november|december|janv|févr|fevr|avr|juil|sept|jan|feb|mar|apr|"
    r"jun|jul|aug|sep|oct|nov|dec|déc)\.?"
)
_BIRTH_DATE = re.compile(
    r"\b(?:née?|date\s+de\s+naissance|date\s+of\s+birth|birth\s*date|dob|born(?:\s+on)?)"
    r"\s*(?:le|:|on)?\s*"
    rf"(?:\d{{1,2}}\s*[/.\- ]\s*\d{{1,2}}\s*[/.\- ]\s*\d{{2,4}}\b"
    rf"|\d{{1,2}}(?:er|st|nd|rd|th)?\s+{_MONTHS}\s+\d{{4}}\b"
    rf"|{_MONTHS}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}\b)",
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


def _has_email(text: str) -> bool:
    for match in _EMAIL.finditer(text):
        local, at, _ = match.group().partition("@")
        following = text[match.end() : match.end() + 1]
        if at and local.lower() in _SSH_USERS and following == ":":
            continue  # git@github.com:org/repo.git (SSH remote)
        return True
    if _EMAIL_CHEZ.search(text):
        return True
    return any(
        _ADDRESS_LIKE_LOCAL.search(match.group(1)) for match in _EMAIL_CHEZ_ANY.finditer(text)
    )


# -- grouped numbers (0.5.1, second round) ---------------------------------------------
# A phone or card number cut into groups by ANY separator ("06|12|34|56|78",
# "(06)(12)(34)(56)(78)", "061 234 567 8", "4111 puis 1111 puis 1111 puis 1111"). The
# groups are joined only when the grouping looks like a number written for a person:
# every group of a phone has 1 to 3 digits, at most one gap made of words ("puis",
# "suivi de", "followed by"), groups separated by a comma and a space count as a list
# (dates with a time, "01, 02, 03, 04 et 05", marks), and a run of two-digit groups that
# grows by a constant step is a list, not a number.

_TOKEN = re.compile(r"\d+|[^\W\d_]+|[^\w]+|_+")
_SYMBOL_GAP = re.compile(r"[\s\-\u2010-\u2015\u2212~*|:+/\\.()\[\]{}<>_\u00b7\u2022;]{1,6}")
_WORD_GAP_FILLER = re.compile(r"[\s,]*")
_MAX_GAP_WORDS = 3
_MAX_GAP_WORD_LENGTH = 12


def _gap_kind(parts: list[str]) -> str | None:
    """``"symbol"``, ``"list"``, ``"word"`` or ``None`` (the run of groups stops)."""
    gap = "".join(parts)
    words = [part for part in parts if part[:1].isalpha()]
    if not words:
        if "," in gap and any(char.isspace() for char in gap):
            return "list" if re.fullmatch(r"\s*,\s*", gap) else None
        if ";" in gap and any(char.isspace() for char in gap):
            return "list" if re.fullmatch(r"\s*;\s*", gap) else None
        return "symbol" if _SYMBOL_GAP.fullmatch(gap) else None
    if len(words) > _MAX_GAP_WORDS or any(len(w) > _MAX_GAP_WORD_LENGTH for w in words):
        return None
    fillers = [part for part in parts if not part[:1].isalpha()]
    if all(_WORD_GAP_FILLER.fullmatch(part) for part in fillers) and parts[0][:1].isspace():
        return "word" if parts[-1][-1:].isspace() else None
    return None


def _digit_runs(text: str) -> Iterator[list[tuple[str, str]]]:
    """Runs of digit groups: ``[(digits, kind of the gap before), ...]``."""
    tokens = _TOKEN.findall(text)
    run: list[tuple[str, str]] = []
    gap: list[str] = []
    for index, token in enumerate(tokens):
        if not token.isdigit():
            gap.append(token)
            continue
        before = tokens[index - 1] if index else ""
        after = tokens[index + 1] if index + 1 < len(tokens) else ""
        if before[:1].isalpha() or after[:1].isalpha():  # "16h45", "AF1234", "v2"
            if run:
                yield run
            run, gap = [], []
            continue
        kind = _gap_kind(gap) if run else "start"
        if kind is None:
            yield run
            run = []
            kind = "start"
        run.append((token, kind))
        gap = []
    if run:
        yield run


def _is_progression(groups: list[str]) -> bool:
    values = [int(group) for group in groups]
    steps = {b - a for a, b in itertools.pairwise(values)}
    return len(groups) >= 4 and all(len(g) == 2 for g in groups) and len(steps) == 1


def _grouped_phone(window: list[tuple[str, str]]) -> bool:
    groups = [digits for digits, _ in window]
    joined = "".join(groups)
    if len(window) < 2 or len(joined) != 10 or not re.fullmatch(r"0[1-9]\d{8}", joined):
        return False
    kinds = [kind for _, kind in window[1:]]
    if "list" in kinds or kinds.count("word") > 1 or not _phone_grouping(groups):
        return False
    return not _is_progression(groups)


def _phone_grouping(groups: list[str]) -> bool:
    """True for a phone-like grouping.

    Groups of one length (1, 2 or 3 digits; the last one may be shorter), possibly after
    single digits ("0 6 12 34 56 78"); not "05 78 006 084" cut out of a NIR.
    """
    lengths = [len(group) for group in groups]
    while len(lengths) > 1 and lengths[0] == 1 and lengths[1] == 1:
        lengths.pop(0)
    if lengths[0] == 1 and len(lengths) > 1:
        lengths.pop(0)
    head, last = lengths[:-1] or lengths, lengths[-1]
    return len(set(head)) == 1 and head[0] <= 3 and last <= head[0]


def _grouped_card(window: list[tuple[str, str]]) -> bool:
    groups = [digits for digits, _ in window]
    joined = "".join(groups)
    if len(window) < 3 or not 13 <= len(joined) <= 19 or "list" in (k for _, k in window[1:]):
        return False
    if any(len(g) != 4 for g in groups[:-1]) or not 1 <= len(groups[-1]) <= 4:
        return False
    return _luhn_ok(joined)


def _has_grouped_number(text: str) -> bool:
    """Phone or card number split into groups by any separator (see above)."""
    for run in _digit_runs(text):
        for start in range(len(run)):
            first = run[start][0]
            if not first.startswith("0") and len(first) != 4:
                continue  # neither a phone (0...) nor a card (groups of 4)
            total = 0
            for end in range(start, len(run)):
                total += len(run[end][0])
                if total > 19:
                    break
                if total == 10 and _grouped_phone(run[start : end + 1]):
                    return True
                if total >= 13 and _grouped_card(run[start : end + 1]):
                    return True
    return False


def _detect_raw(text: str) -> bool:
    """The rules, on ``text`` as is (no normalization)."""
    if _has_email(text) or _has_phone(text) or _has_grouped_number(text):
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

# Invisible characters: every format character (Unicode category Cf: zero-width spaces,
# joiners, bidi marks, soft hyphen, the invisible TAG characters U+E0000-E007F...) and
# the variation selectors are removed; blank-looking letters and symbols (braille blank,
# Hangul fillers) count as spaces.
_VARIATION_SELECTORS = re.compile("[\u034f\u180b-\u180d\ufe00-\ufe0f\U000e0100-\U000e01ef]")
_BLANKS = str.maketrans(dict.fromkeys("\u2800\u3164\u115f\u1160\uffa0\u2028\u2029", " "))
_FULL_STOPS = str.maketrans({"\u3002": ".", "\uff61": ".", "\u2024": ".", "\ufe52": "."})
# Letters drawn as an "@" (NFKC would turn them into a plain "a").
_AT_LOOKALIKES = str.maketrans(dict.fromkeys("\u24d0\u24b6\u249c", "@"))
_SPACES = re.compile(r"\s{2,}")
_SEPARATORS = re.compile(r"(?<=[^\W_])[._/]+(?=[^\W_])")
# A word written one character at a time ("j e a n . d u p o n t @ ...").
_SPACED_CHARACTERS = re.compile(r"(?<!\S)(?:\S ){5,}\S(?!\S)")
# The letter O typed for a zero in front of digits ("O6 12 34 56 78").
_LETTER_O_FOR_ZERO = re.compile(r"(?<![^\W\d_])[Oo](?=\d)")
_BASE64 = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{16,}={0,2}")
_MAX_DECODE_ROUNDS = 3

_UNITS = {
    "zéro": 0, "zero": 0, "un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4,
    "cinq": 5, "six": 6, "sept": 7, "huit": 8, "neuf": 9, "dix": 10, "onze": 11,
    "douze": 12, "treize": 13, "quatorze": 14, "quinze": 15, "seize": 16,
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}  # fmt: skip
_TENS = {
    "vingt": 20, "vingts": 20, "trente": 30, "quarante": 40, "cinquante": 50, "soixante": 60,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90,
}  # fmt: skip
_NUMBERS = sorted([*_UNITS, *_TENS], key=len, reverse=True)
_WORD = r"\b(?:" + "|".join([*_NUMBERS, "et"]) + r")\b"
_NUMBER_WORDS = re.compile(rf"{_WORD}(?:[\s,;.-]+{_WORD})+", re.IGNORECASE)
# One number word right before digits ("zéro 6 12 34 56 78").
_NUMBER_WORD_BEFORE_DIGITS = re.compile(
    r"\b(?:" + "|".join(_NUMBERS) + r")\b(?=[\s,;.-]*\d)", re.IGNORECASE
)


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
    """``text`` with French or English number words replaced by their digits."""

    def replace(match: re.Match[str]) -> str:
        words = [w.lower() for w in re.findall(r"[^\W\d_]+", match.group())]
        return _words_to_digits(words)

    replaced = _NUMBER_WORDS.sub(replace, text)
    return _NUMBER_WORD_BEFORE_DIGITS.sub(replace, replaced)


def _ascii_digits(text: str) -> str:
    """Non-ASCII digits as ASCII.

    Decimal digits of any script, and digits drawn in a circle that NFKC leaves alone
    (``❶``, ``➀``, ``⓿``).
    """

    def ascii_digit(char: str) -> str:
        if char.isascii():
            return char
        value = unicodedata.digit(char, None)
        return str(value) if value is not None else char

    return "".join(ascii_digit(char) for char in text)


def _strip_invisible(text: str) -> str:
    kept = "".join(char for char in text if unicodedata.category(char) != "Cf")
    return _VARIATION_SELECTORS.sub("", kept).translate(_BLANKS)


def normalize_for_detection(text: str) -> str:
    """Canonical form of ``text`` for the rules (see the module).

    NFKC, invisible characters removed (every Unicode format character, TAG characters
    included), blank-looking characters made spaces, ideographic full stops and non-ASCII
    digits (any script, circled) made ASCII, HTML entities and URL encoding decoded (a
    few rounds, for double encodings).

    >>> normalize_for_detection("jean\uff20exemple\u3002fr \u0660\u0666 %40 &#64;")
    'jean@exemple.fr 06 @ @'
    """
    normalized = unicodedata.normalize("NFKC", text)
    for _ in range(_MAX_DECODE_ROUNDS):
        decoded = urllib.parse.unquote(html.unescape(normalized))
        if decoded == normalized:
            break
        normalized = unicodedata.normalize("NFKC", decoded)
    normalized = _strip_invisible(normalized).translate(_FULL_STOPS)
    return _ascii_digits(normalized)


def _decoded_chunks(text: str, depth: int = 2) -> Iterator[str]:
    """Base64 chunks of ``text`` that decode to UTF-8 text.

    Standard or URL-safe, and the chunks found inside them (two levels: double base64).
    """
    for chunk in _BASE64.findall(text):
        standard = chunk.replace("-", "+").replace("_", "/").rstrip("=")
        standard += "=" * (-len(standard) % 4)
        try:
            decoded = base64.b64decode(standard, validate=True).decode("utf-8")
        except (binascii.Error, ValueError):  # UnicodeDecodeError is a ValueError
            continue
        yield decoded
        if depth > 1:
            yield from _decoded_chunks(decoded, depth - 1)


# Escapes typed as text: "\u0040", "\x40", quoted-printable "=40".
_ESCAPES = re.compile(r"\\u([0-9a-fA-F]{4})|\\x([0-9a-fA-F]{2})|=([0-9A-F]{2})")


def _unescaped(text: str) -> str:
    return _ESCAPES.sub(lambda m: chr(int(next(g for g in m.groups() if g), 16)), text)


def _separated(normalized: str) -> str:
    """Runs of spaces collapsed, ``.``/``_``/``/`` between letters or digits made spaces."""
    return _SPACES.sub(" ", _SEPARATORS.sub(" ", _SPACES.sub(" ", normalized)))


def _variants_of(normalized: str) -> Iterator[str]:
    yield normalized
    collapsed = _SPACES.sub(" ", normalized)
    yield collapsed
    separated = _separated(normalized)
    yield separated
    yield _SPACED_CHARACTERS.sub(lambda m: m.group().replace(" ", ""), collapsed)
    yield _LETTER_O_FOR_ZERO.sub("0", separated)
    yield _SPACES.sub(" ", _spelled_numbers(separated))


def detection_variants(text: str) -> Iterator[str]:
    """Normalized variants of ``text`` checked by :func:`detect_pii` (raw text excluded)."""
    normalized = normalize_for_detection(text)
    yield from _variants_of(normalized)
    unescaped = _unescaped(normalized)
    if unescaped != normalized:
        yield from _variants_of(normalize_for_detection(unescaped))
    folded = text.translate(_AT_LOOKALIKES)
    if folded != text:
        yield normalize_for_detection(folded)
    for decoded in _decoded_chunks(normalized):
        yield from _variants_of(normalize_for_detection(decoded))


def detect_pii(text: str) -> bool:
    """True if ``text`` seems to contain personal data (see the module).

    The rules are applied to the raw text, then to its normalized variants
    (:func:`detection_variants`).

    Example:
        >>> detect_pii("Écrivez-moi à jean@exemple.fr"), detect_pii("Bonjour")
        (True, False)
        >>> detect_pii("jean.dupont\uff20exemple.fr"), detect_pii("06|12|34|56|78")
        (True, True)
    """
    if _detect_raw(text):
        return True
    return any(_detect_raw(variant) for variant in dict.fromkeys(detection_variants(text)))


BUILTIN_DETECTORS: dict[str, Detector] = {"pii": detect_pii}
