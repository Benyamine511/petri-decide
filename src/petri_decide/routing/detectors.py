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
  ``0033 6...``; without the 0, round 3b: ``6 12 34 56 78`` or nine digits after a phone
  word) and international ones in the ``+code`` or ``00code`` format (8 to 15 digits);
* IBAN, upper or lower case, grouped or not, cut by line breaks or by up to three
  linking words (third round of 0.6.0), **validated by the mod 97 check digits**;
* French social security number (NIR, 15 digits, Corsica 2A/2B, key introduced by
  ``clé`` or not), **validated by its key**;
* bank cards (13 to 19 digits, **validated by Luhn**; a grouped SIRET
  ``123 456 789 01234`` or a valid EAN-13 barcode is not taken for a card).

* street addresses (``12 rue de la Paix``, ``12 r. de la Paix``, ``3 bis avenue Foch``,
  ``221 Baker Street``; types that are everyday words, such as ``place`` or ``cours``,
  need a capitalized name) and dates of birth introduced by a keyword (``né le``,
  ``date de naissance``, ``DDN``, ``date of birth``, ``DOB``, ``born on``, and since the
  third round of 0.6.0 Spanish, German, Italian, Portuguese and Dutch keywords such as
  ``fecha de nacimiento`` or ``geboren am``), in digits, ISO (``1985-04-03``) or with
  the month in words (0.6.0).

**Normalization (0.6.0).** The rules are applied to the raw text **and** to normalized
variants, so that a copy-paste or a disguise does not hide a format the module covers:
Unicode NFKC, every invisible format character removed (Unicode category Cf: zero-width
spaces, soft hyphens, bidi marks, TAG characters), blank-looking characters made spaces,
digits of any script or drawn in a circle made ASCII, letters drawn as an ``@``
(``ⓐ``), ideographic full stops, HTML entities, URL encoding, ``\u0040``-style and
quoted-printable escapes decoded, base64 chunks decoded (two levels), runs of spaces
collapsed, words written one character at a time joined, the letter O typed for a zero,
French and English numbers written in words (with ``cent``/``mille``,
``hundred``/``thousand``). Third round: HTML/XML tags and comments and address
comments such as ``(perso)`` removed, CSS escapes (a backslash and a hexadecimal code)
decoded, punctuation lookalikes (Greek question mark, middle dots...) read as dots,
single letters between digit groups read as separators. Round 3b: enclosing marks
(keycaps) removed, two-dot leader and combining dot below read as dots, brace escapes
(a backslash, then ``u{40}``) and three-digit octal escapes decoded, spaces around the
``@`` and a spaced dot, ``septante``, ``huitante``/``octante``, ``nonante``; UUIDs and
hexadecimal hashes are ignored. The normalization lives in :mod:`._pii_text`, the
grouped numbers in :mod:`._pii_numbers`.

**Grouped numbers.** A phone or card number cut into groups by **any** separator
(``06|12|34|56|78``, ``(06)(12)(34)(56)(78)``, ``061 234 567 8``, ``06 12 34 suivi de 56
78``, ``4111 puis 1111 puis 1111 puis 1111``) is found when the grouping looks like a
number written for a person: groups of one length, at most one gap made of words for a
phone, no list separator (``01, 02, 03, 04 et 05``, a date followed by a time) and no
constant progression. See :func:`detection_variants`.

Since 0.8.0, hexadecimal text (contiguous, ``0x``-prefixed, or byte pairs separated by a
space or a colon) is decoded when it gives printable UTF-8 text, before the hash removal.

Not found (known limits): names alone, cities alone, other encodings (base32, ROT13,
reversed text), numbers written in words in another language than French
or English, identifiers without checksum or fixed format (passport, driving licence,
licence plate, IP address), and anything that needs understanding the meaning (use
``gliner-entities`` or your own NER detector for them).
"""

from __future__ import annotations

import hashlib
import itertools
import re
import threading
from collections import OrderedDict
from collections.abc import Callable

from ._pii_numbers import card_number_ok, has_grouped_number
from ._pii_text import (
    detection_variants,
    hex_decoded_chunks,
    normalize_for_detection,
    without_hex_ids,
)
from ._pii_text import words_to_digits as _words_to_digits  # noqa: F401 (tests, 0.6.0)
from ._secrets import detect_secret

__all__ = [
    "BUILTIN_DETECTORS",
    "PII_CACHE_SIZE",
    "Detector",
    "clear_detection_cache",
    "detect_pii",
    "detection_variants",
    "iban_ok",
    "nir_ok",
    "normalize_for_detection",
]

Detector = Callable[[str], bool]

# The bare everyday words "at" and "chez" are not here: see _EMAIL_WORD.
_AT = (
    r"(?:\s*@\s*|\s*[\(\[\{<]\s*(?:at|arobase|arrobase|chez|@)\s*[\)\]\}>]\s*"
    r"|\s+(?:at[\s-]sign|arobase|arrobase)\s+)"
)
# A dot with spaces on BOTH sides is a dot of an address ("jean @ exemple . fr", round
# 3b); a sentence end (". " only) is not.
_DOT = r"(?:\.|\s*[\(\[\{<]\s*(?:dot|point)\s*[\)\]\}>]\s*|\s+(?:dot|point|\.)\s+)"
# The look-behind anchors the local part on a token boundary: without it, every start
# position re-scanned the rest of the text (quadratic, 12 s for 20,000 characters, 0.5.0).
_EMAIL = re.compile(
    rf"(?<![\w.+-])[\w.+-]+(?:@|{_AT})[\w-]+(?:{_DOT}[\w-]+)*{_DOT}[a-z]{{2,24}}\b",
    re.IGNORECASE,
)
# "jean at exemple dot com", "jean chez exemple point fr": "at" and "chez" are everyday
# words (the price at amazon.fr, les prix chez darty.com, at a point of sale), so they
# stand for "@" only with evidence that an address is meant (0.6.1): a local part
# that looks like an address ("." "_" or a digit in it: "jean.dupont chez exemple point
# bzh"), a domain whose dots are written out too with a top-level domain people actually
# write ("exemple point fr"; not "a point of sale"), or an e-mail word just before
# ("mail : jean at exemple.fr").
_COMMON_TLDS = (
    r"(?:com|net|org|info|biz|io|co|me|eu|fr|be|ch|de|uk|es|it|ca|lu|nl|pt|at|us|ma|tn|"
    r"dz|sn|ci|re|mc|pl|se|dk|no|fi|ie|cz|gr|ro|hu|br|ar|mx|jp|cn|in|au|nz|ru)"
)
_EMAIL_WORD = re.compile(
    rf"(?<![\w.+-])([\w.+-]++)\s+(?:at|chez)\s+([\w-]+(?:{_DOT}[\w-]+)*{_DOT}([a-z]{{2,24}}))\b",
    re.IGNORECASE,
)
_SPELLED_DOT = re.compile(r"\s(?:dot|point)\s|[\(\[\{<]\s*(?:dot|point)\s*[\)\]\}>]", re.IGNORECASE)
_EMAIL_CUE = re.compile(
    r"\b(?:e-?mail|mail|courriel|adresse\s+[ée]lectronique|electronic\s+address)\b", re.IGNORECASE
)
_EMAIL_CUE_WINDOW = 40
_COMMON_TLD = re.compile(_COMMON_TLDS, re.IGNORECASE)
_ADDRESS_LIKE_LOCAL = re.compile(r"[._\d]")
# "git clone git@github.com:org/repo.git", "scp f deploy@host.org:/srv": an SSH/SCP
# remote (address followed by ":" and a path) is not a person's address, but only with a
# technical cue (round 3b: "jean.dupont@exemple.fr:/contact" is an address): a repository
# path (".git") or a remote command earlier on the line. A login right after ssh/sftp
# ("ssh -p 2200 user@host") is not an address either.
_REMOTE_PATH = re.compile(r":[\w.~-]*/(\S*)")
_REMOTE_COMMAND = re.compile(r"\b(?:ssh|scp|sftp|rsync|git|hg|svn)\b", re.IGNORECASE)
_LOGIN_COMMAND = re.compile(
    r"\b(?:ssh|sftp)\s++(?:-\w++(?:\s++[^\s@-][^\s@]*+)?\s++)*+$", re.IGNORECASE
)

# French phone numbers: 0X XX XX XX XX with **one** separator used throughout (space, dot
# or dash, or none), +33 / 0033. Mixed separators ("09 16 20 25 16" cut out of a date
# and a time) are left to the grouped-number rule. Digits glued to two capital letters
# are a code (ISIN "US0378331005", a parcel reference), not a phone (third round).
_PHONE_FR = re.compile(
    r"(?<![\d+])(?<![A-Z]{2})(?:(?:\+|00)33[\s.-]?(?:\(0\)[\s.-]?)?|0)[1-9]([\s.-]?)\d{2}"
    r"(?:\1\d{2}){3}(?!\d)"
)
# A French number without its leading 0 (round 3b): the 1-2-2-2-2 grouping of a mobile
# (6 or 7) with one separator, or nine digits right after a phone word ("tél.",
# "phone:", a "tel" key of the data, also stored as a float "761428539.0").
_PHONE_FR_NO_ZERO = re.compile(r"(?<![\w+.,-])[67]([\s.-])(\d{2})(?:\1(\d{2})){3}(?![.,-]?\d)")
_PHONE_WORD_NUMBER = re.compile(
    r"\b(?i:t[ée]l(?:[ée]phone)?|phone|mobile|portable|gsm|whatsapp|cell(?:phone)?)"
    r"[^\w\n]{0,6}(?<!\d)[1-9]\d{8}(?:\.0)?(?![\d,]|\.\d)"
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
# IBAN groups separated by linking words ("FR76 3000 puis 6000", "then", "dann"): up to
# three short lowercase words between a group and the next one (third round).
_IBAN_WORD_GAP = re.compile(r"(?<=[0-9A-Z])(?:[\s,]+[a-zà-öø-ÿ]{1,12}){1,3}[\s,:]+(?=[0-9A-Z]{2})")
_MAX_IBAN_GAP = 4

_NIR = re.compile(
    r"(?<![\dA-Za-z])([1-478])[\s.-]?(\d{2})[\s.-]?(0[1-9]|1[0-2]|[2-9]\d)[\s.-]?"
    r"(\d{2}|2[ABab])[\s.-]?(\d{3})[\s.-]?(\d{3})"
    r"(?:[\s.-]*+(?i:cl[ée]f?|key)\s*+:?\s*+|[\s.-]?)(\d{2})(?![\dA-Za-z])"
)

# Street addresses: a number, a street type, then a name. Types that are also everyday
# words ("3 cours de formation", "4 place settings", "1 square mile") need a capitalized
# name; an article is a whole word ("boulevard designs" does not start with "des"); an
# English street name followed by an ordinary lowercase word is a noun phrase ("5 Wall
# Street analyses"), not an address (third round).
_ARTICLES = r"(?:(?i:de\s+la\s+|de\s+l'\s*|du\s+|des\s+|de\s+|la\s+|le\s+|les\s+|l'\s*|d'\s*))"
_NUMBER = r"(?<![\w,.])\d{1,4}(?:\s?(?i:bis|ter|b|t))?,?\s+"
_CAPITAL = r"[A-ZÀ-ÖØ-Þ]"
_AFTER_EN_STREET = (
    r"(?![\w])(?!\s+(?!(?:and|or|in|at|near|on|to|is|was|where|with|for|from|but|which|that|"
    r"since|apt|suite|unit|floor)\b)[a-z]{2,})"
)
_STREET = re.compile(
    rf"{_NUMBER}(?i:rue|r\.|avenue|av\.|boulevard|bd|allée|allee|impasse|quai|faubourg|fbg|"
    rf"rond-point|lotissement|résidence|residence)\s+(?:{_ARTICLES}{{1,2}}[^\W\d_]|{_CAPITAL})"
    rf"|{_NUMBER}(?i:place|cours|square|passage|sentier|chemin|route|voie)\s+"
    rf"{_ARTICLES}{{0,2}}{_CAPITAL}"
    r"|(?<![\w,.])\d{1,5}[A-Za-z]?\s+(?:[A-Z][a-z]+\s+){1,3}"
    r"(?:Street|St\.|Road|Rd\.|Lane|Ln\.|Avenue|Ave\.|Boulevard|Blvd\.|Drive|Dr\.|Way|Court)"
    + _AFTER_EN_STREET
)
# Dates of birth: a keyword (French, English, Spanish, German, Italian, Portuguese,
# Dutch; third round), then a date in digits (day first or ISO year first) or with the
# month in words.
_MONTH_TEXT = """
janvier février fevrier mars avril mai juin juillet août aout septembre octobre novembre
décembre decembre january february march april may june july august september october
november december enero febrero marzo abril mayo junio julio agosto septiembre setiembre
octubre noviembre diciembre januar jänner februar märz maerz juni juli oktober dezember
gennaio febbraio aprile maggio giugno luglio settembre ottobre dicembre janeiro fevereiro
março marco maio junho julho setembro outubro novembro dezembro januari februari maart
mei augustus janv févr fevr avr juil sept jan feb mar apr jun jul aug sep oct nov dec déc
"""
_MONTH_NAMES = _MONTH_TEXT.split()
_MONTHS = "(?:" + "|".join(sorted(set(_MONTH_NAMES), key=len, reverse=True)) + r")\.?"
_BIRTH_KEYWORDS = (
    r"(?:née?|date\s+de\s+naissance|d\.?\s?d\.?\s?n\.?|date\s+of\s+birth|birth\s*date|"
    r"d\.?o\.?b\.?|born(?:\s+on)?|fecha\s+de\s+nacimiento|nacid[oa](?:\s+el)?|"
    r"geburtsdatum|geb\.|geboren(?:\s+(?:am|op))?|data\s+di\s+nascita|(?-i:nat[oa])\s+il|"
    r"data\s+de\s+nascimento|nascid[oa](?:\s+em)?|geboortedatum)"
)
_BIRTH_DATE = re.compile(
    rf"(?<!\w){_BIRTH_KEYWORDS}\s*(?:le|:|on|el|am|il|em|op)?\s*:?\s*"
    r"(?:\d{1,2}\s*[/.\- ]\s*\d{1,2}\s*[/.\- ]\s*\d{2,4}\b"
    r"|(?:19|20)\d{2}\s*[/.\-]\s*\d{1,2}\s*[/.\-]\s*\d{1,2}\b"
    rf"|\d{{1,2}}(?:er|st|nd|rd|th|\.)?\s+(?:de\s+)?{_MONTHS}\s+(?:de\s+)?\d{{4}}\b"
    rf"|{_MONTHS}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}\b)",
    re.IGNORECASE,
)

# A calendar date (year first, or day first with a four-digit year), with or without its
# time, that no other digit group touches is a timestamp, not a number (0.6.1):
# "[2024-05-16 22:55:09]" holds the groups "05 16 22 55 09" of a phone, and the
# quoted-printable decoding turns "at=2024-05-16" into "at 24-05-16". It is made a space
# before the rules and the decodings, except after a birth keyword (a date of birth is
# personal data). A date or a time next to other digit groups ("2024-06-12 34:56:78") is
# left to the rules.
_DATE = "|".join(
    rf"(?:19|20)\d{{2}}{sep}(?:0[1-9]|1[0-2]){sep}(?:0[1-9]|[12]\d|3[01])"
    rf"|(?:0[1-9]|[12]\d|3[01]){sep}(?:0[1-9]|1[0-2]){sep}(?:19|20)\d{{2}}"
    for sep in ("-", "/", r"\.")
)
_TIME = (
    r"(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:[.,]\d{1,9})?)?"
    r"(?:\s?(?:Z|[+-](?:[01]\d|2[0-3]):?[0-5]\d))?"
)
_ONE_TIMESTAMP = rf"(?:{_DATE})(?:(?:T|\s+|\s+(?:à|a|at)\s+){_TIME})?"
# Consecutive timestamps ("from 2024-05-16 22:55:09 to ...", columns) form one block.
_TIMESTAMP = re.compile(
    rf"(?<!\d)(?<!\d[\s:./-]){_ONE_TIMESTAMP}(?:[\s,;|]+{_ONE_TIMESTAMP})*(?![\s:./-]*\d)"
)
_BIRTH_BEFORE = re.compile(
    rf"(?<!\w){_BIRTH_KEYWORDS}\s*(?:le|:|on|el|am|il|em|op)?\s*:?\s*$", re.IGNORECASE
)
_BIRTH_WINDOW = 40


def _without_timestamps(text: str) -> str:
    """``text`` with its timestamps made spaces (dates of birth kept)."""

    def blank(match: re.Match[str]) -> str:
        before = text[max(0, match.start() - _BIRTH_WINDOW) : match.start()]
        return match.group() if _BIRTH_BEFORE.search(before) else " "

    return _TIMESTAMP.sub(blank, text)


_CARD_CANDIDATE = re.compile(r"(?<!\d)(?:\d[\s-]?){13,19}(?!\d)")
_SIRET_GROUPED = re.compile(r"^\d{3}[\s-]\d{3}[\s-]\d{3}[\s-]\d{5}$")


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


def _ascii_alnum(char: str) -> bool:
    return char.isalnum() and char.isascii()


def _next_group(text: str, index: int) -> int | None:
    """Start of the next group after a gap of spaces, line breaks or dashes (or None)."""
    end = index
    while end < len(text) and end - index < _MAX_IBAN_GAP and text[end] in " \t\r\n-":
        end += 1
    return end if end > index and end < len(text) and _ascii_alnum(text[end]) else None


def _iban_block(text: str, position: int) -> tuple[list[str], list[int]]:
    """Characters of a possible IBAN at ``position``, and the lengths where a group ends.

    Groups may be separated by spaces, line breaks or dashes (up to four characters).
    """
    compact: list[str] = []
    cuts: list[int] = []
    index: int | None = position
    while index is not None and index < len(text) and len(compact) < 34:
        if not _ascii_alnum(text[index]):
            index = _next_group(text, index) if compact else None
            continue
        compact.append(text[index])
        index += 1
        if index >= len(text) or not _ascii_alnum(text[index]):
            cuts.append(len(compact))
    return compact, cuts


def _contains_iban(text: str) -> bool:
    for start in _IBAN_START.finditer(text):
        compact, cuts = _iban_block(text, start.start())
        expected = _IBAN_LENGTHS.get("".join(compact[:2]).upper())
        lengths = [n for n in cuts if n >= 15 and (expected is None or n == expected)]
        if expected is None:
            lengths = lengths[-1:]  # country not listed: the whole block only
        if any(iban_ok("".join(compact[:n])) for n in lengths):
            return True
    return False


def _has_iban(text: str) -> bool:
    if not _IBAN_START.search(text):
        return False
    if _contains_iban(text):
        return True
    joined = _IBAN_WORD_GAP.sub(" ", text)
    return joined != text and _contains_iban(joined)


def nir_ok(match: re.Match[str]) -> bool:
    """True if the captured NIR has a valid key (97 - number mod 97)."""
    sex, year, month, department, commune, order, key = match.groups()
    department = department.upper()
    number = f"{sex}{year}{month}{department}{commune}{order}"
    number = number.replace("2A", "19", 1) if department == "2A" else number
    number = number.replace("2B", "18", 1) if department == "2B" else number
    return 97 - int(number) % 97 == int(key)


def _has_phone(text: str) -> bool:
    """French or international phone number in ``text`` as is."""
    if _PHONE_FR.search(text) or _PHONE_WORD_NUMBER.search(text):
        return True
    return _has_phone_without_zero(text) or _has_international_phone(text)


def _has_phone_without_zero(text: str) -> bool:
    for match in _PHONE_FR_NO_ZERO.finditer(text):
        tail = [int(group) for group in re.findall(r"\d{2}", match.group()[1:])]
        if len({b - a for a, b in itertools.pairwise(tail)}) > 1:
            return True  # a constant step ("6 10 20 30 40") is a list
    return False


def _has_international_phone(text: str) -> bool:
    for match in _PHONE_INTL.finditer(text):
        number = match.group()
        groups = re.findall(r"\d+", number)
        if len(groups) > 1 and groups[1].startswith("00"):
            continue  # "0021 0043 0065": the national part never starts with 00
        international = number.startswith("00")
        count = sum(char.isdigit() for char in number) - (2 if international else 0)
        if (9 if international else 8) <= count <= 15:
            return True
    return False


def _technical_remote(text: str, start: int, end: int) -> bool:
    """True for ``user@host:path`` with a technical cue, or a login after ssh/sftp."""
    line = text[text.rfind("\n", 0, start) + 1 : start]
    if _LOGIN_COMMAND.search(line):
        return True
    path = _REMOTE_PATH.match(text, end)
    if path is None:
        return False
    return path.group(1).rstrip(".,;:!?)").endswith(".git") or bool(_REMOTE_COMMAND.search(line))


def _has_email(text: str) -> bool:
    for match in _EMAIL.finditer(text):
        if "@" in match.group() and _technical_remote(text, match.start(), match.end()):
            continue  # SSH/SCP remote or login: git clone git@github.com:org/repo.git
        return True
    return any(_word_email(text, match) for match in _EMAIL_WORD.finditer(text))


def _word_email(text: str, match: re.Match[str]) -> bool:
    """An address written with "at" or "chez" for "@", when evidence says so (0.6.1)."""
    local, domain, tld = match.groups()
    if _ADDRESS_LIKE_LOCAL.search(local):
        return True
    if _SPELLED_DOT.search(domain) and _COMMON_TLD.fullmatch(tld):
        return True
    return bool(_EMAIL_CUE.search(text, max(0, match.start() - _EMAIL_CUE_WINDOW), match.start()))


def _has_card(text: str) -> bool:
    for match in _CARD_CANDIDATE.finditer(text):
        candidate = match.group().strip(" -")
        digits = re.sub(r"\D", "", candidate)
        if not _SIRET_GROUPED.match(candidate) and card_number_ok(digits):
            return True
    return False


def _has_nir(text: str) -> bool:
    return any(nir_ok(match) for match in _NIR.finditer(text))


_RULES: tuple[Callable[[str], bool], ...] = (
    _has_email,
    _has_phone,
    has_grouped_number,
    lambda text: bool(_STREET.search(text) or _BIRTH_DATE.search(text)),
    _has_nir,
    _has_iban,
    _has_card,
)


def _detect_raw(text: str) -> bool:
    """The rules, on ``text`` as is (no normalization); timestamps are not numbers."""
    text = _without_timestamps(text)  # also after a decoding that formed one (0.6.1)
    return any(rule(text) for rule in _RULES)


PII_CACHE_SIZE = 4096
"""Results of :func:`detect_pii` kept, keyed by a 128-bit BLAKE2b fingerprint of the text
(0.7.0): the same request text is checked once per executor and per output, which took
2/3 of the CPU of a run (benchmarks/load.py). The texts themselves are not kept."""

_PII_CACHE: OrderedDict[bytes, bool] = OrderedDict()
_PII_CACHE_LOCK = threading.Lock()


def clear_detection_cache() -> None:
    """Empty the cache of :func:`detect_pii`."""
    with _PII_CACHE_LOCK:
        _PII_CACHE.clear()


def detect_pii(text: str) -> bool:
    """True if ``text`` seems to contain personal data (see the module).

    The rules are applied to the raw text, then to its normalized variants
    (:func:`detection_variants`). The result is cached per text fingerprint
    (:data:`PII_CACHE_SIZE`).

    Example:
        >>> detect_pii("Écrivez-moi à jean@exemple.fr"), detect_pii("Bonjour")
        (True, False)
        >>> detect_pii("jean.dupont\uff20exemple.fr"), detect_pii("06|12|34|56|78")
        (True, True)
    """
    key = hashlib.blake2b(text.encode("utf-8", "surrogatepass"), digest_size=16).digest()
    with _PII_CACHE_LOCK:
        cached = _PII_CACHE.get(key)
        if cached is not None:
            _PII_CACHE.move_to_end(key)
            return cached
    found = _detect_pii_uncached(text)
    with _PII_CACHE_LOCK:
        _PII_CACHE[key] = found
        while len(_PII_CACHE) > PII_CACHE_SIZE:
            _PII_CACHE.popitem(last=False)
    return found


def _detect_pii_uncached(text: str) -> bool:
    # Hexadecimal text decoded first (0.8.0, audit B4): the hash removal below erased a
    # hex-encoded address before any rule could read it.
    if any(_detect_text(decoded) for decoded in hex_decoded_chunks(text)):
        return True
    return _detect_text(text)


def _detect_text(text: str) -> bool:
    text = without_hex_ids(text)  # UUIDs and hashes are identifiers (round 3b)
    text = _without_timestamps(text)  # before the decodings ("at=2024-..."), 0.6.1
    if _detect_raw(text):
        return True
    return any(_detect_raw(variant) for variant in dict.fromkeys(detection_variants(text)))


BUILTIN_DETECTORS: dict[str, Detector] = {"pii": detect_pii, "secret": detect_secret}
