"""Entropy estimate of an audit key, aware of trivial patterns (internal, 0.6.0).

The estimate of the first round of 0.6.0 (length x Shannon entropy per character)
refused ``kkkk...`` and ``abab...`` but not the alphabet, keyboard rows, ``0123...`` or
``password...``
(SecOps I8). The key is now cut, from left to right, into the longest trivial pattern
at each position (sequence of consecutive characters, keyboard row, run of one
character, common word) and the remaining characters; a pattern costs only the few bits
needed to name it, the remaining characters keep their Shannon estimate, and a key made
of one repeated block costs that block. It stays a heuristic: a random-looking phrase
known to an attacker is not detected.
"""

from __future__ import annotations

import math
from collections import Counter

__all__ = ["estimated_key_bits"]

_MIN_PATTERN = 3
_KEYBOARD_ROWS = (
    "1234567890",
    "azertyuiop",
    "qwertyuiop",
    "qwertzuiop",
    "qsdfghjklm",
    "asdfghjkl",
    "wxcvbn",
    "zxcvbnm",
    "yxcvbnm",
    "&é\"'(-è_çà",
    "!@#$%^&*()",
)
_ROWS = _KEYBOARD_ROWS + tuple(row[::-1] for row in _KEYBOARD_ROWS)
_COMMON_WORDS = (
    "password",
    "passwd",
    "passe",
    "motdepasse",
    "secret",
    "admin",
    "root",
    "letmein",
    "welcome",
    "bienvenue",
    "changeme",
    "default",
    "qwerty",
    "azerty",
    "iloveyou",
    "monkey",
    "dragon",
    "master",
    "bonjour",
    "soleil",
    "sunshine",
    "princess",
    "football",
    "baseball",
    "petri",
)
_WORD_BITS = math.log2(len(_COMMON_WORDS)) + 1.0  # which word, and its case
_START_BITS = math.log2(95)  # first character of a sequence or a run


def _shannon(text: str) -> float:
    """Length x Shannon entropy per character (0.0 for an empty or uniform text)."""
    if not text:
        return 0.0
    total = len(text)
    per_char = -sum(n / total * math.log2(n / total) for n in Counter(text).values())
    return max(0.0, per_char * total)


def _sequence_length(text: str, start: int) -> int:
    """Length of the run of consecutive code points (step +1 or -1) starting at ``start``."""
    if start + 1 >= len(text):
        return 1
    step = ord(text[start + 1]) - ord(text[start])
    if step not in (-1, 1):
        return 1
    end = start + 1
    while end + 1 < len(text) and ord(text[end + 1]) - ord(text[end]) == step:
        end += 1
    return end - start + 1


def _run_length(text: str, start: int) -> int:
    """Length of the run of one character starting at ``start``."""
    end = start
    while end + 1 < len(text) and text[end + 1] == text[start]:
        end += 1
    return end - start + 1


def _row_length(text: str, start: int) -> int:
    """Longest keyboard-row substring starting at ``start``."""
    best = 1
    for row in _ROWS:
        index = row.find(text[start])
        if index < 0:
            continue
        length = 0
        while (
            start + length < len(text)
            and index + length < len(row)
            and text[start + length] == row[index + length]
        ):
            length += 1
        best = max(best, length)
    return best


def _word_length(text: str, start: int) -> int:
    """Length of the longest common word starting at ``start`` (0 if none)."""
    return max((len(w) for w in _COMMON_WORDS if text.startswith(w, start)), default=0)


def _period(text: str) -> int:
    """Length of the shortest block whose repetition gives ``text``."""
    n = len(text)
    for size in range(1, n // 2 + 1):
        if n % size == 0 and text[:size] * (n // size) == text:
            return size
    return n


def estimated_key_bits(value: str) -> float:
    """Rough entropy estimate of a key, in bits, discounting trivial patterns.

    See the module. Never negative.
    """
    if not value:
        return 0.0
    block = _period(value)
    if block < len(value):
        return estimated_key_bits(value[:block]) + math.log2(len(value) // block)
    lowered = value.lower()
    remaining: list[str] = []
    bits = 0.0
    i = 0
    while i < len(lowered):
        word = _word_length(lowered, i)
        pattern = max(
            _sequence_length(lowered, i), _run_length(lowered, i), _row_length(lowered, i)
        )
        if word >= max(pattern, 4):
            bits += _WORD_BITS
            i += word
        elif pattern >= _MIN_PATTERN:
            bits += _START_BITS + math.log2(pattern) + 1.0  # start, length, direction
            i += pattern
        else:
            remaining.append(value[i])
            i += 1
    return max(0.0, bits + _shannon("".join(remaining)))
