"""Built-in ``token-pii`` detector: the ``pii`` rules OR a token-classification PII model.

0.7.0. Default model: ``Wismut/nym-pii-multilingual`` (MIT, mmBERT-base, 40 PII types,
about 23 languages including French), run with onnxruntime from its INT8 export (no
PyTorch) or with transformers.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import NamedTuple

__all__ = ["TokenSpan", "aggregate_simple"]


class TokenSpan(NamedTuple):
    """A decoded group of tokens: model label (without ``B-``/``I-``), offsets, score."""

    label: str
    start: int
    end: int
    score: float


def _tag(label: str) -> tuple[str, str]:
    """``("B", type)`` or ``("I", type)``; a label without prefix continues (like ``I-``)."""
    if label.startswith(("B-", "I-")):
        return label[0], label[2:]
    return "I", label


def _best(logits: Sequence[float]) -> tuple[int, float]:
    """Argmax and its softmax probability (numerically stable)."""
    top = max(logits)
    index = list(logits).index(top)
    return index, 1.0 / sum(math.exp(value - top) for value in logits)


def aggregate_simple(
    text: str,
    offsets: Sequence[tuple[int, int]],
    special: Sequence[int],
    logits: Sequence[Sequence[float]],
    id2label: Mapping[int, str],
) -> list[TokenSpan]:
    """Decode token logits like transformers' ``aggregation_strategy="simple"``.

    Per-token argmax (special tokens skipped); consecutive tokens are grouped while their
    type is the same and the tag is not ``B-``; a group's score is the mean of its tokens'
    probabilities; ``O`` groups are dropped. ``text`` is accepted for symmetry with the
    offsets (spans are ``text[start:end]``).
    """
    del text  # offsets index into it; kept in the signature for readability of callers
    if not len(offsets) == len(special) == len(logits):
        raise ValueError("offsets, special and logits must have the same length")
    groups: list[list[tuple[str, float, tuple[int, int]]]] = []
    for offset, is_special, row in zip(offsets, special, logits, strict=True):
        if is_special:
            continue
        index, score = _best(row)
        bi, kind = _tag(id2label[index])
        if groups and kind == groups[-1][-1][0] and bi != "B":
            groups[-1].append((kind, score, (int(offset[0]), int(offset[1]))))
        else:
            groups.append([(kind, score, (int(offset[0]), int(offset[1])))])
    return [
        TokenSpan(
            group[0][0],
            group[0][2][0],
            group[-1][2][1],
            sum(item[1] for item in group) / len(group),
        )
        for group in groups
        if group[0][0] != "O"
    ]
