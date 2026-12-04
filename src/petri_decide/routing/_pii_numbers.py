"""Grouped numbers for the ``pii`` detector (0.6.0, second and third rounds).

A phone or card number cut into groups by ANY separator ("06|12|34|56|78",
"(06)(12)(34)(56)(78)", "061 234 567 8", "4111 puis 1111 puis 1111 puis 1111") is found
when the grouping looks like a number written for a person: every group of a phone has
1 to 3 digits, at most one gap made of words ("puis", "suivi de", "followed by"),
groups separated by a comma and a space count as a list (dates with a time, "01, 02,
03, 04 et 05", marks), and a run of groups of one length that grows by a constant step
is a list, not a number.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterator

__all__ = ["card_number_ok", "ean13_ok", "has_grouped_number", "luhn_ok"]

_TOKEN = re.compile(r"\d+|[^\W\d_]+|[^\w]+|_+")
_SYMBOL_GAP = re.compile(r"[\s\-\u2010-\u2015\u2212~*|:+/\\.()\[\]{}<>_\u00b7\u2022;]{1,6}")
_LIST_GAP = re.compile(r"\s*[,;]\s*")
_WORD_GAP_FILLER = re.compile(r"[\s,]*")
_MAX_GAP_WORDS = 3
_MAX_GAP_WORD_LENGTH = 12

Group = tuple[str, str]  # (digits, kind of the gap before)


def luhn_ok(digits: str) -> bool:
    """Luhn check: rules out most digit sequences that are not cards."""
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char) * (2 if index % 2 else 1)
        total += value - 9 if value > 9 else value
    return total % 10 == 0


def ean13_ok(digits: str) -> bool:
    """EAN-13 barcode check digit (weights 1 and 3)."""
    total = sum(int(char) * (3 if index % 2 else 1) for index, char in enumerate(digits[:12]))
    return len(digits) == 13 and (10 - total % 10) % 10 == int(digits[12])


def card_number_ok(digits: str) -> bool:
    """13 to 19 digits passing Luhn, except an EAN-13 barcode (round 3b).

    A product barcode passes Luhn one time in ten; a 13-digit number that also passes the
    EAN-13 check is read as a barcode (13-digit cards, an old Visa format, are rare).
    """
    if not 13 <= len(digits) <= 19 or not luhn_ok(digits):
        return False
    return not ean13_ok(digits)


def _symbol_gap_kind(gap: str) -> str | None:
    """Gap without letters: a list separator (", ", "; "), symbols, or neither."""
    if any(char in ",;" for char in gap) and any(char.isspace() for char in gap):
        return "list" if _LIST_GAP.fullmatch(gap) else None
    return "symbol" if _SYMBOL_GAP.fullmatch(gap) else None


def _word_gap_kind(parts: list[str], words: list[str]) -> str | None:
    """Gap made of a few short words between spaces ("puis", "suivi de")."""
    if len(words) > _MAX_GAP_WORDS or any(len(word) > _MAX_GAP_WORD_LENGTH for word in words):
        return None
    fillers = [part for part in parts if not part[:1].isalpha()]
    if not all(_WORD_GAP_FILLER.fullmatch(part) for part in fillers):
        return None
    return "word" if parts[0][:1].isspace() and parts[-1][-1:].isspace() else None


def gap_kind(parts: list[str]) -> str | None:
    """``"symbol"``, ``"list"``, ``"word"`` or ``None`` (the run of groups stops)."""
    words = [part for part in parts if part[:1].isalpha()]
    return _word_gap_kind(parts, words) if words else _symbol_gap_kind("".join(parts))


def _glued_to_letters(tokens: list[str], index: int) -> bool:
    """Digits glued to letters ("16h45", "AF1234", "v2") are not a group."""
    before = tokens[index - 1] if index else ""
    after = tokens[index + 1] if index + 1 < len(tokens) else ""
    return before[:1].isalpha() or after[:1].isalpha()


def digit_runs(text: str) -> Iterator[list[Group]]:
    """Runs of digit groups: ``[(digits, kind of the gap before), ...]``."""
    tokens = _TOKEN.findall(text)
    run: list[Group] = []
    gap: list[str] = []
    for index, token in enumerate(tokens):
        if not token.isdigit():
            gap.append(token)
            continue
        kind = gap_kind(gap) if run else "start"
        gap = []
        if _glued_to_letters(tokens, index):
            if run:
                yield run
            run = []
            continue
        if kind is None:
            yield run
            run, kind = [], "start"
        run.append((token, kind))
    if run:
        yield run


def _is_progression(groups: list[str]) -> bool:
    """Four groups or more of one length growing by a constant step: a list."""
    if len(groups) < 4 or len({len(group) for group in groups}) != 1:
        return False
    values = [int(group) for group in groups]
    return len({b - a for a, b in itertools.pairwise(values)}) == 1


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


def _kinds(window: list[Group]) -> list[str]:
    return [kind for _, kind in window[1:]]


def _grouped_phone(window: list[Group]) -> bool:
    groups = [digits for digits, _ in window]
    if len(window) < 2 or not re.fullmatch(r"0[1-9]\d{8}", "".join(groups)):
        return False
    kinds = _kinds(window)
    if "list" in kinds or kinds.count("word") > 1:
        return False
    return _phone_grouping(groups) and not _is_progression(groups)


def _grouped_card(window: list[Group]) -> bool:
    groups = [digits for digits, _ in window]
    joined = "".join(groups)
    if len(window) < 3 or not 13 <= len(joined) <= 19 or "list" in _kinds(window):
        return False
    if any(len(group) != 4 for group in groups[:-1]) or not 1 <= len(groups[-1]) <= 4:
        return False
    return card_number_ok(joined)


def _number_in(run: list[Group], start: int) -> bool:
    """A phone or a card starting at the group ``start`` of ``run``."""
    total = 0
    for end in range(start, len(run)):
        total += len(run[end][0])
        if total > 19:
            return False
        window = run[start : end + 1]
        if (total == 10 and _grouped_phone(window)) or (total >= 13 and _grouped_card(window)):
            return True
    return False


def has_grouped_number(text: str) -> bool:
    """Phone or card number split into groups by any separator (see the module)."""
    for run in digit_runs(text):
        for start, (first, _) in enumerate(run):
            # Neither a phone (0...) nor a card (groups of 4) can start elsewhere.
            if (first.startswith("0") or len(first) == 4) and _number_in(run, start):
                return True
    return False
