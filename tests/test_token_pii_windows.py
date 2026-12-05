"""TP-8: ``token-pii`` reads long texts in overlapping windows (nothing is cut silently).

The tokenizer runs without truncation; a text longer than ``WINDOW_CHARS`` characters is
read in windows cut at a space, overlapping by ``WINDOW_OVERLAP`` characters, and the
entities are given with their offsets in the whole text, without duplicates. The texts of
the study (at most 1082 characters) are read in one window, as measured.
"""

from __future__ import annotations

import pytest

import token_pii_fakes as fakes
from petri_decide.routing import gliner, token_pii
from petri_decide.routing.token_pii import WINDOW_CHARS, WINDOW_OVERLAP, TokenPiiDetector


@pytest.fixture(autouse=True)
def _fresh_cache():
    gliner.clear_shared_models()
    yield
    gliner.clear_shared_models()


@pytest.fixture
def detector(monkeypatch, tmp_path):
    seen: dict = {"hub": tmp_path / "hub"}
    fakes.install(monkeypatch, seen)
    fakes.write_model(tmp_path / "local")
    return TokenPiiDetector(
        model=str(tmp_path / "local"), labels={"GIVEN_NAME": "personne", "SURNAME": "personne"}
    ), seen


def test_window_sizes():
    assert (WINDOW_CHARS, WINDOW_OVERLAP) == (2000, 200)


def test_a_short_text_is_read_once(detector):
    tok, seen = detector
    text = "je suis Jean Dupont " + "mot " * 200
    tok.entities(text)
    assert seen["encoded"] == [text]


def test_a_long_text_is_read_in_overlapping_windows(detector):
    tok, seen = detector
    text = "Jean " + "mot " * 1200 + "Dupont fin"
    found = tok.entities(text)
    assert [(e.text, e.start) for e in found] == [("Jean", 0), ("Dupont", text.index("Dupont"))]
    assert all(len(chunk) <= WINDOW_CHARS for chunk in seen["encoded"])
    assert len(seen["encoded"]) >= 3
    joined = seen["encoded"][0]
    for chunk in seen["encoded"][1:]:  # consecutive windows overlap
        assert chunk[:50] in joined
        joined = chunk


def test_a_name_on_a_window_boundary_is_found_once_and_whole(detector):
    tok, _ = detector
    for shift in range(12):
        text = "x" * (WINDOW_CHARS - 6 - shift) + " Marie Hugo et la suite " + "mot " * 300
        found = tok.entities(text)
        assert [e.text for e in found] == ["Marie", "Hugo"], shift
        assert tok(text) is True


def test_windows_without_spaces_are_cut_anyway():
    text = "x" * 4500
    windows = token_pii._windows(text)
    assert windows[0] == (0, WINDOW_CHARS) and windows[-1][1] == len(text)
    assert all(b - a <= WINDOW_CHARS for a, b in windows)
    assert all(windows[i + 1][0] < windows[i][1] for i in range(len(windows) - 1))
