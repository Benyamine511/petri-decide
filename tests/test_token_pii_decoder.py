"""TP-1: decoding of a token-classification model, as transformers' "simple" aggregation.

The ``token-pii`` detector (0.7.0) decodes the logits itself, so the ONNX backend needs no
PyTorch and both backends decode identically. Reference: ``TokenClassificationPipeline``
with ``aggregation_strategy="simple"`` (per-token argmax, a group continues while the tag
is the same and not ``B-``, mean score, ``O`` dropped, special tokens skipped). Measured on
the 1556 texts of the study: 4 texts differ from the pipeline, only in the 4th decimal of a
score or on an empty word (fr-search/results/check-decoder.txt).
"""

from __future__ import annotations

import math

import pytest

from petri_decide.routing.token_pii import TokenSpan, aggregate_simple

ID2LABEL = {
    0: "O",
    1: "B-GIVEN_NAME",
    2: "I-GIVEN_NAME",
    3: "B-SURNAME",
    4: "I-SURNAME",
    5: "EMAIL",
}


def row(index: int, high: float = 5.0) -> list[float]:
    """Logits whose argmax is ``index``."""
    return [high if i == index else 0.0 for i in range(len(ID2LABEL))]


def prob(high: float = 5.0) -> float:
    return math.exp(high) / (math.exp(high) + len(ID2LABEL) - 1)


TEXT = "je suis Jean Pierre Dupont"
#        0123456789012345678901234
OFFSETS = [(0, 0), (0, 2), (3, 7), (8, 12), (13, 19), (20, 26), (0, 0)]
SPECIAL = [1, 0, 0, 0, 0, 0, 1]


def test_groups_names_drops_o_and_special_tokens():
    logits = [row(1), row(0), row(0), row(1), row(2, 3.0), row(3), row(1)]
    spans = aggregate_simple(TEXT, OFFSETS, SPECIAL, logits, ID2LABEL)
    assert [(s.label, TEXT[s.start : s.end]) for s in spans] == [
        ("GIVEN_NAME", "Jean Pierre"),
        ("SURNAME", "Dupont"),
    ]
    assert spans[0].score == pytest.approx((prob(5.0) + prob(3.0)) / 2)
    assert spans[1].score == pytest.approx(prob())
    assert isinstance(spans[0], TokenSpan)


def test_b_tag_starts_a_new_group_of_the_same_type():
    logits = [row(0), row(0), row(0), row(1), row(1), row(0), row(0)]
    spans = aggregate_simple(TEXT, OFFSETS, SPECIAL, logits, ID2LABEL)
    assert [TEXT[s.start : s.end] for s in spans] == ["Jean", "Pierre"]


def test_i_tag_of_another_type_starts_a_new_group():
    logits = [row(0), row(0), row(0), row(2), row(4), row(4), row(0)]
    spans = aggregate_simple(TEXT, OFFSETS, SPECIAL, logits, ID2LABEL)
    assert [(s.label, TEXT[s.start : s.end]) for s in spans] == [
        ("GIVEN_NAME", "Jean"),
        ("SURNAME", "Pierre Dupont"),
    ]


def test_label_without_prefix_is_a_continuation_tag():
    logits = [row(0), row(5), row(5), row(0), row(0), row(0), row(0)]
    spans = aggregate_simple(TEXT, OFFSETS, SPECIAL, logits, ID2LABEL)
    assert [(s.label, TEXT[s.start : s.end]) for s in spans] == [("EMAIL", "je suis")]


def test_o_between_two_entities_separates_them_and_nothing_found():
    logits = [row(0)] * 7
    assert aggregate_simple(TEXT, OFFSETS, SPECIAL, logits, ID2LABEL) == []
    assert aggregate_simple("", [], [], [], ID2LABEL) == []


def test_softmax_is_stable_for_large_logits():
    logits = [row(0), row(1, 1000.0), row(0), row(0), row(0), row(0), row(0)]
    (span,) = aggregate_simple(TEXT, OFFSETS, SPECIAL, logits, ID2LABEL)
    assert span.score == pytest.approx(1.0)


def test_lengths_must_agree():
    with pytest.raises(ValueError, match="same length"):
        aggregate_simple(TEXT, OFFSETS, SPECIAL[:-1], [row(0)] * 7, ID2LABEL)
