"""Normalized variants of a text for the ``pii`` detector (0.6.0, three rounds).

The rules run on the raw text **and** on these variants, so that a copy-paste or a
disguise does not hide a format the detector covers. See :func:`detection_variants`.
"""

from __future__ import annotations

import base64
import binascii
import html
import re
import unicodedata
import urllib.parse
from collections.abc import Iterator

__all__ = [
    "detection_variants",
    "hex_decoded_chunks",
    "join_letter_gaps",
    "normalize_for_detection",
    "without_hex_ids",
    "words_to_digits",
    "words_to_numbers",
]

# Invisible characters: every format character (Unicode category Cf: zero-width spaces,
# joiners, bidi marks, soft hyphen, the invisible TAG characters U+E0000-E007F...), every
# enclosing mark (category Me: the keycap U+20E3, enclosing circles; round 3b) and the
# variation selectors are removed; blank-looking letters and symbols (braille blank,
# Hangul fillers) count as spaces.
_VARIATION_SELECTORS = re.compile("[\u034f\u180b-\u180d\ufe00-\ufe0f\U000e0100-\U000e01ef]")
_BLANKS = str.maketrans(dict.fromkeys("\u2800\u3164\u115f\u1160\uffa0\u2028\u2029", " "))
# Full stops and dots that look like a "." (third round: Greek question mark and ano
# teleia, middle dots, one-dot and two-dot leaders, the combining dot below, Armenian
# and Arabic full stops, dot operators), folded BEFORE NFKC (which would turn U+037E
# into ";" and U+2025 into "..").
_DOTS = str.maketrans(
    dict.fromkeys(
        "\u3002\uff61\u2024\u2025\u0323\ufe52\u037e\u0387\u00b7\u30fb\uff65\u2027"
        "\u0589\u06d4\u2219\u22c5\u2e31\u2e33",
        ".",
    )
)
# Letters drawn as an "@" (NFKC would turn them into a plain "a").
_AT_LOOKALIKES = str.maketrans(dict.fromkeys("\u24d0\u24b6\u249c", "@"))
_SPACES = re.compile(r"\s{2,}")
_SEPARATORS = re.compile(r"(?<=[^\W_])[._/]+(?=[^\W_])")
# A word written one character at a time ("j e a n . d u p o n t @ ...").
_SPACED_CHARACTERS = re.compile(r"(?<!\S)(?:\S ){5,}\S(?!\S)")
# The letter O typed for a zero in front of digits ("O6 12 34 56 78").
_LETTER_O_FOR_ZERO = re.compile(r"(?<![^\W\d_])[Oo](?=\d)")
# Digit groups separated by single letters ("07x45y23z11w90", "06 a 45 b 23"): three
# letter gaps at least (third round); "16h45" or "A1B2" alone are left alone.
_GAP_SYMBOLS = r"[\s\-.|/_]{0,2}"
_LETTER_GAP = re.compile(rf"{_GAP_SYMBOLS}[^\W\d_]{_GAP_SYMBOLS}")
# 0.8.1 (external audit of 0.8.0): the former regex
# ``(?<!\w)\d{1,4}(?:GAP\d{1,4}){3,}(?!\w)`` rescanned the rest of a run from every digit
# group when the run ended on a letter ("6a 6a ... 6a"): quadratic (~19 s on 60 000
# characters). :func:`join_letter_gaps` gives the same result with one linear scan.
_DIGIT_RUN = re.compile(r"\d+")
_WORD_CHAR = re.compile(r"\w")
_MIN_LETTER_GAPS = 3
_MAX_GROUP_DIGITS = 4
# Hexadecimal identifiers (round 3b): a UUID (8-4-4-4-12) or a hash of 32 hexadecimal
# characters or more is ignored; 1 % of random UUIDs and hashes held a "phone", an IBAN
# or a "card" (digits glued to the letters a-f). A German IBAN (22 characters) is not one.
_HEX_ID = re.compile(
    r"(?<![\w-])(?:0[xX])?"  # 0.8.0 reviews (R8-5): "0x" + hash is an identifier too
    r"(?:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"|[0-9a-fA-F]{32,})(?![\w-])"
)
# Hexadecimal text (0.8.0, audit B4, then the 0.8.0 reviews S8-1, R8-2 and RC-07): byte
# pairs, contiguous or separated by 1 to 3 of " \t\n\r,;:_-", each optionally prefixed by
# "0x" or "\x" (a C or JavaScript array), plus a trailing odd nibble (second alignment). A
# run never starts after a hex digit. Linear: a separator or a prefix never starts with a
# hex digit other than the "0" of "0x", so a run can only be read one way (no backtracking
# across pairs, no trailing assertion), and runs do not overlap.
_HEX_PREFIX = r"(?:0[xX]|\\[xX])"
_HEX_RUN = re.compile(
    rf"(?<![0-9A-Fa-f]){_HEX_PREFIX}?[0-9A-Fa-f]{{2}}"
    rf"(?:(?:[\s,;:_-]{{1,3}}{_HEX_PREFIX}?|{_HEX_PREFIX})?[0-9A-Fa-f]{{2}})*[0-9A-Fa-f]?"
)
_HEX_NOISE = re.compile(r"0[xX](?=[0-9A-Fa-f])|\\[xX]|[^0-9A-Fa-f]")
_MIN_HEX_BYTES = 6
_MIN_HEX_PRINTABLE = 5  # "a@b.fr" is 6 characters
_HEX_ROUNDS = 2  # hex of hex, base64 of hex
_HEX_JUNK = re.compile("\x00{4,}")
_BASE64 = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{16,}={0,2}")
_MAX_DECODE_ROUNDS = 3

# Markup (third round): HTML comments, tags, and RFC 5322 comments glued to an address
# ("jean(perso)@...", "jean@(bureau)exemple.fr").
_HTML_COMMENT = re.compile(r"<!--.{0,500}?-->", re.DOTALL)
_HTML_TAG = re.compile(r"</?[A-Za-z][^<>]{0,300}>")
_ADDRESS_COMMENT = re.compile(
    r"(?<=[\w.+-])\([^()\s]{1,40}\)(?=@)|(?<=@)\([^()\s]{1,40}\)(?=\w)"
    r"|(?<![\w)])\([^()\s]{1,40}\)(?=[\w.+-]{1,64}@)"
)

# Escapes typed as text: "\u0040", "\u{40}" (round 3b), "\x40", quoted-printable "=40",
# CSS "\40 " or "\000040" (1 to 6 hex digits, then an optional white space; third
# round); three-digit octal escapes ("\100", round 3b) give a second decoded form, as
# "\100" is also a CSS escape.
_OCTAL_ESCAPE = re.compile(r"\\([0-3][0-7]{2})")
_ESCAPES = re.compile(
    r"\\u\{([0-9a-fA-F]{1,6})\}|\\u([0-9a-fA-F]{4})|\\x([0-9a-fA-F]{2})|=([0-9A-F]{2})"
    r"|\\([0-9a-fA-F]{1,6})(?:\r\n|[ \t\n])?"
)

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
    "septante": 70, "huitante": 80, "octante": 80, "nonante": 90,  # Belgium, Switzerland
}  # fmt: skip
_HUNDRED = frozenset({"cent", "cents", "hundred"})
_THOUSAND = frozenset({"mille", "thousand"})
_NUMBERS = sorted([*_UNITS, *_TENS, *_HUNDRED, *_THOUSAND], key=len, reverse=True)
_WORD = r"\b(?:" + "|".join([*_NUMBERS, "et", "and"]) + r")\b"
_NUMBER_WORDS = re.compile(rf"{_WORD}(?:[\s,;.-]+{_WORD})+", re.IGNORECASE)
# One number word right before digits ("zéro 6 12 34 56 78").
_NUMBER_WORD_BEFORE_DIGITS = re.compile(
    r"\b(?:" + "|".join(_NUMBERS) + r")\b(?=[\s,;.-]*\d)", re.IGNORECASE
)


class _Number:
    """One number being read from words: thousands, hundreds, then 0 to 99."""

    def __init__(self) -> None:
        self.thousands: int | None = None
        self.hundreds: int | None = None
        self.rest: int | None = None

    @property
    def empty(self) -> bool:
        return self.thousands is None and self.hundreds is None and self.rest is None

    @property
    def compound(self) -> bool:
        return self.thousands is not None or self.hundreds is not None

    def small(self) -> int:
        return (self.hundreds or 0) * 100 + (self.rest or 0)

    def value(self) -> int:
        return (self.thousands or 0) + self.small()

    def add_thousand(self) -> bool:
        if self.thousands is not None:
            return False
        self.thousands = (self.small() or 1) * 1000
        self.hundreds = self.rest = None
        return True

    def add_hundred(self) -> bool:
        if self.hundreds is not None or (self.rest is not None and not 1 <= self.rest <= 99):
            return False
        self.hundreds, self.rest = self.rest or 1, None
        return True

    def add_tens(self, value: int) -> bool:
        if self.rest is not None:
            return False
        self.rest = value
        return True

    def add(self, word: str, tens: int | None) -> bool:
        """Add ``word`` (``tens``: value of a tens word); False: it starts a new number."""
        if word in _THOUSAND:
            return self.add_thousand()
        if word in _HUNDRED:
            return self.add_hundred()
        if tens is not None:
            return self.add_tens(tens)
        return self.add_unit(_UNITS[word])

    def add_unit(self, value: int) -> bool:
        rest = self.rest
        if rest is None:
            self.rest = value
            return True
        if rest >= 20 and rest % 10 == 0 and 1 <= value <= (19 if rest in (60, 80) else 9):
            self.rest = rest + value
            return True
        return False


def words_to_digits(words: list[str]) -> str:
    """French or English number words (one number after another) as a digit string.

    ``["zéro", "six", "douze"]`` → ``"0612"``; ``soixante-dix-huit`` → ``"78"``;
    ``quatre-vingt-douze`` → ``"92"``; ``quatre mille neuf cent soixante-dix`` →
    ``"4970"`` (third round: ``mille``/``cent``, ``thousand``/``hundred``); ``septante``,
    ``huitante``/``octante``, ``nonante`` (round 3b).
    """
    return "".join(words_to_numbers(words))


def words_to_numbers(words: list[str]) -> list[str]:
    """The numbers of :func:`words_to_digits`, one string per number."""
    digits: list[str] = []
    number = _Number()

    def flush() -> None:
        nonlocal number
        if not number.empty:
            digits.append(str(number.value()))
        number = _Number()

    words = [word for word in words if word not in ("et", "and")]
    index = 0
    while index < len(words):
        word = words[index]
        tens = _TENS.get(word)
        if word == "quatre" and words[index + 1 : index + 2] in (["vingt"], ["vingts"]):
            tens, index = 80, index + 1
        if not number.add(word, tens):
            flush()
            number.add(word, tens)
        if number.rest == 0 and not number.compound:
            flush()  # "zéro" is a digit of its own
        index += 1
    flush()
    return digits


def _spelled_numbers(text: str, joiner: str = "") -> str:
    """``text`` with French or English number words replaced by their digits.

    ``joiner`` separates the numbers: ``""`` reads "zéro six douze" as ``0612``, ``" "``
    as ``0 6 12`` (round 3b: a phone spelled without its leading "zéro" keeps its
    grouping).
    """

    def replace(match: re.Match[str]) -> str:
        words = [w.lower() for w in re.findall(r"[^\W\d_]+", match.group())]
        return joiner.join(words_to_numbers(words))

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
    kept = "".join(char for char in text if unicodedata.category(char) not in ("Cf", "Me"))
    return _VARIATION_SELECTORS.sub("", kept).translate(_BLANKS)


def normalize_for_detection(text: str) -> str:
    """Canonical form of ``text`` for the rules (see the module).

    NFKC, invisible characters removed (every Unicode format character, TAG characters
    included), blank-looking characters made spaces, full stops and dot look-alikes made
    ``.``, non-ASCII digits (any script, circled) made ASCII, HTML entities and URL
    encoding decoded (a few rounds, for double encodings).

    >>> normalize_for_detection("jean\uff20exemple\u3002fr \u0660\u0666 %40 &#64;")
    'jean@exemple.fr 06 @ @'
    """
    normalized = unicodedata.normalize("NFKC", text.translate(_DOTS))
    for _ in range(_MAX_DECODE_ROUNDS):
        decoded = urllib.parse.unquote(html.unescape(normalized))
        if decoded == normalized:
            break
        normalized = unicodedata.normalize("NFKC", decoded.translate(_DOTS))
    normalized = _strip_invisible(normalized).translate(_DOTS)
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


def _escaped_char(match: re.Match[str]) -> str:
    code = int(next(group for group in match.groups() if group), 16)
    if code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
        return match.group()
    return chr(code)


def _unescaped(text: str) -> str:
    return _ESCAPES.sub(_escaped_char, text)


def _unescaped_octal(text: str) -> str:
    return _OCTAL_ESCAPE.sub(lambda match: chr(int(match.group(1), 8)), text)


def _hex_texts(run: str) -> Iterator[str]:
    """Texts a hex run can encode: UTF-8, and UTF-16 LE/BE when NUL bytes abound."""
    digits = _HEX_NOISE.sub("", run)
    alignments = [digits] if len(digits) % 2 == 0 else [digits[:-1], digits[1:]]
    for aligned in alignments:
        if len(aligned) < 2 * _MIN_HEX_BYTES:
            continue
        data = bytes.fromhex(aligned)
        yield data.decode("utf-8", "replace")
        if data.count(0) * 4 >= len(data):
            even = data[: len(data) // 2 * 2]
            yield even.decode("utf-16-le", "replace")
            yield even.decode("utf-16-be", "replace")
            yield data[1:][: (len(data) - 1) // 2 * 2].decode("utf-16-le", "replace")


def _readable(char: str) -> bool:
    return (char.isprintable() and char != "\ufffd") or char in "\t\n\r"


def _hex_decodings(run: str) -> Iterator[str]:
    """Readable parts of the decodings of a hex run (0.8.0 reviews S8-1, R8-2).

    A decoded text is cut where 4 non-printable characters follow one another (padding,
    a binary header) and trimmed of its non-printable ends; a part is kept if it holds
    :data:`_MIN_HEX_PRINTABLE` visible characters and at most one non-printable character
    in 10 (a control byte slipped into a text), the non-printable characters made a line
    break, then removed. Random bytes (a hash, a UUID) are about half non-printable:
    their parts are refused.
    """
    for decoded in _hex_texts(run):
        marked = "".join(char if _readable(char) else "\x00" for char in decoded)
        for junk_cut in _HEX_JUNK.split(marked):
            part = junk_cut.strip("\x00")
            bad = part.count("\x00")
            visible = sum(not char.isspace() for char in part) - bad
            if visible >= _MIN_HEX_PRINTABLE and bad * 10 <= len(part):
                yield part.replace("\x00", "\n")
                if bad:
                    yield part.replace("\x00", "")


def hex_decoded_chunks(text: str, depth: int = _HEX_ROUNDS) -> Iterator[str]:
    r"""Readable decodings of the hexadecimal runs of ``text`` (0.8.0, audit B4).

    The printable parts of a run are kept, so one control byte (``00``, ``01``, a
    trailing ``ff``) no longer hides the text (0.8.0 reviews); separators ``- , ; : _``,
    blanks and ``0x``/``\x`` prefixes per byte, an odd nibble (both alignments) and
    UTF-16 are read. Each run is also replaced in its context (``jean@<hex domain>``),
    and the decodings are decoded again (``depth`` rounds: hex of hex, base64 of hex).

    A hash, a UUID or a commit SHA decodes to random bytes: their printable parts are
    short and rarely a format, and a decoded text only flags if a rule finds a format in
    it (0 flagged on the random hashes, UUIDs and bytes of the tests).
    """
    found: dict[str, None] = {}
    replaced = False

    def substitute(match: re.Match[str]) -> str:
        nonlocal replaced
        decodings = list(_hex_decodings(match.group()))
        for decoded in decodings:
            found.setdefault(decoded)
        if not decodings:
            return match.group()
        replaced = True
        return decodings[0].replace("\n", " ")

    in_context = _HEX_RUN.sub(substitute, text)
    if replaced and in_context.strip() not in found:
        found.setdefault(in_context)
    yield from found
    if depth > 1:
        for decoded in list(found):
            yield from hex_decoded_chunks(decoded, depth - 1)
        for chunk in _decoded_chunks(text, depth=1):
            yield from hex_decoded_chunks(chunk, depth - 1)


def without_hex_ids(text: str) -> str:
    """``text`` with UUIDs and hexadecimal hashes (32 characters or more) made spaces."""
    return _HEX_ID.sub(" ", text)


def _without_markup(text: str, joiner: str) -> str:
    """HTML comments and tags replaced by ``joiner``, address comments removed."""
    text = _HTML_TAG.sub(joiner, _HTML_COMMENT.sub(joiner, text))
    return _ADDRESS_COMMENT.sub("", text)


def _word_at(text: str, index: int) -> bool:
    return 0 <= index < len(text) and _WORD_CHAR.match(text, index) is not None


def join_letter_gaps(text: str) -> str:
    r"""Digit groups separated by single letters joined by spaces (``07x45y23z11w90``).

    Same result as ``re.sub`` of ``(?<!\w)\d{1,4}(?:GAP\d{1,4}){3,}(?!\w)`` (GAP: one
    letter between up to two of ``\s-.|/_`` on each side), each match having its gaps
    replaced by a space; but **linear** (0.8.1). The text is cut into maximal digit
    runs; a *chain* is a maximal sequence of runs of 1 to 4 digits whose separators are
    all gaps. The regex, leftmost then greedy, matches in a chain from its first run not
    preceded by a word character to its last run not followed by one, provided at least
    three gaps lie between them; nothing else in the chain can match.
    """
    runs = [(m.start(), m.end()) for m in _DIGIT_RUN.finditer(text)]
    pieces: list[str] = []
    done = 0  # text[:done] is already in pieces
    index = 0
    while index < len(runs):
        start, end = runs[index]
        if end - start > _MAX_GROUP_DIGITS:
            index += 1
            continue
        last = index  # extend the chain
        while (
            last + 1 < len(runs)
            and runs[last + 1][1] - runs[last + 1][0] <= _MAX_GROUP_DIGITS
            and _LETTER_GAP.fullmatch(text, runs[last][1], runs[last + 1][0]) is not None
        ):
            last += 1
        ends = [k for k in range(index, last + 1) if not _word_at(text, runs[k][1])]
        if ends:
            final = ends[-1]
            first = next(
                (
                    k
                    for k in range(index, final - _MIN_LETTER_GAPS + 1)
                    if not _word_at(text, runs[k][0] - 1)
                ),
                None,
            )
            if first is not None:
                begin, finish = runs[first][0], runs[final][1]
                pieces.append(text[done:begin])
                pieces.append(_LETTER_GAP.sub(" ", text[begin:finish]))
                done = finish
        index = last + 1
    if not pieces:
        return text
    pieces.append(text[done:])
    return "".join(pieces)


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
    yield _SPACES.sub(" ", _spelled_numbers(separated, " "))
    yield join_letter_gaps(collapsed)


def _rewritten(normalized: str) -> Iterator[str]:
    """Forms of ``normalized`` with escapes decoded or markup removed (if any)."""
    unescaped = _unescaped(normalized)
    if unescaped != normalized:
        yield normalize_for_detection(unescaped)
    octal = _unescaped_octal(normalized)
    if octal != normalized:
        yield normalize_for_detection(octal)
    if "<" in normalized or "(" in normalized:
        for joiner in ("", " "):
            bare = _without_markup(normalized, joiner)
            if bare != normalized:
                yield bare
                if unescaped != normalized:
                    yield normalize_for_detection(_unescaped(bare))


def detection_variants(text: str) -> Iterator[str]:
    """Normalized variants of ``text`` checked by the ``pii`` detector (raw text excluded)."""
    normalized = normalize_for_detection(text)
    yield from _variants_of(normalized)
    for rewritten in dict.fromkeys(_rewritten(normalized)):
        yield from _variants_of(rewritten)
    folded = text.translate(_AT_LOOKALIKES)
    if folded != text:
        yield normalize_for_detection(folded)
    for decoded in _decoded_chunks(normalized):
        yield from _variants_of(normalize_for_detection(decoded))
