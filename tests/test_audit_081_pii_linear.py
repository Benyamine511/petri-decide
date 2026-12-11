"""0.8.1, external audit of 0.8.0, point 3: quadratic ``pii`` detector, unbounded egress.

* ``"6a " * n`` took 0.15 s at 6 k characters, 2.2 s at 24 k, 9 s at 48 k: the variant
  that joins digit groups separated by single letters (``07x45y23z11w90``) was a regex
  (``_LETTER_GAPS``) that rescanned the rest of the run from every digit group when the
  run ended on a letter. It is now a linear scan, equivalent on every input (property
  test against the 0.8.0 regex).
* The run ``data`` given to the egress guard was not bounded by any ``max_chars`` (only
  the routed text is, at the decision gate): a large ``data`` held the guard's CPU. The
  egress content (text, failure summary, data, outputs) is now bounded by
  :data:`~petri_decide.execution.egress.EGRESS_MAX_CHARS`: beyond, the flag ``too_long``
  blocks, fail-closed, without running the detectors.
"""

from __future__ import annotations

import re
import time

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import petri_decide as pd
from petri_decide.execution import egress
from petri_decide.routing import _pii_text
from petri_decide.routing.detectors import clear_detection_cache, detect_pii

# The 0.8.0 regex, kept as the reference of the behavior.
_GAP_SYMBOLS = r"[\s\-.|/_]{0,2}"
_OLD_GAP = re.compile(rf"{_GAP_SYMBOLS}[^\W\d_]{_GAP_SYMBOLS}")
_OLD_GAPS = re.compile(rf"(?<!\w)\d{{1,4}}(?:{_OLD_GAP.pattern}\d{{1,4}}){{3,}}(?!\w)")


def _old(text: str) -> str:
    return _OLD_GAPS.sub(lambda m: _OLD_GAP.sub(" ", m.group()), text)


def _timed(function, *args) -> float:
    started = time.perf_counter()
    function(*args)
    return time.perf_counter() - started


def _best(function, *args) -> float:
    """Fastest of 3 runs: shared CI runners add noise to a single wall-clock measure."""
    return min(_timed(function, *args) for _ in range(3))


@pytest.mark.parametrize("suffix", ["", "g"])
def test_letter_gaps_is_linear_on_the_audit_input(suffix):
    """No absolute wall-clock bound (it depends on the machine: 14 ms locally, 53 to
    58 ms on some CI runners): the scan must scale linearly, and the 0.8.0 regex, run on
    a quarter of the input, must be far slower (measured locally: 14 ms for the scan on
    60 k characters, 1.18 s for the 0.8.0 regex on 15 k)."""
    small = _best(_pii_text.join_letter_gaps, "6a " * 5000 + suffix)  # 15 000 characters
    large = _best(_pii_text.join_letter_gaps, "6a " * 20000 + suffix)  # 60 000 characters
    # 4x the input: ~4x the time when linear, ~16x when quadratic (0.8.0).
    assert large < 8 * small + 0.05, (small, large)
    old_small = _timed(_old, "6a " * 5000 + suffix)
    assert large < old_small / 4, (large, old_small)


@pytest.mark.parametrize("suffix", ["", "g"])
def test_detect_pii_on_the_audit_input_is_fast(suffix):
    """0.8.0: ~19 s on this input (measured 2026-12-11), quadratic."""
    clear_detection_cache()
    text = "6a " * 20000 + suffix
    assert _timed(detect_pii, text) < 1.0
    assert detect_pii(text) is False


def test_detect_pii_scales_linearly():
    clear_detection_cache()
    small = min(_timed(detect_pii, "6a " * 5000 + "ghk"[i]) for i in range(3))
    large = min(_timed(detect_pii, "6a " * 20000 + "ghk"[i]) for i in range(3))
    # 4x the input: ~4x the time when linear, ~16x when quadratic (0.8.0).
    assert large < 8 * small + 0.05, (small, large)


ALPHABET = "0123456789abxé -._|/_,²"


@settings(max_examples=3000, deadline=None)
@given(st.text(alphabet=ALPHABET, max_size=40))
def test_join_letter_gaps_is_the_0_8_0_regex(text):
    assert _pii_text.join_letter_gaps(text) == _old(text)


@pytest.mark.parametrize(
    "text",
    [
        "07x45y23z11w90",
        "rappel 06 a 45 b 23 c 11 d 90",
        "06-a-45-b-23-c-11-d-90",
        "1a2b3c4 5x",
        "x1a2b3c4",
        "12345a1b2c3",
        "1a2b3c4d",
        "16h45",
        "A1B2",
        "6a " * 50,
        "6a 6a 6a 6 ",
        "1a2b3c4 et 5a6b7c8",
        "1_a2b3c4",
    ],
)
def test_join_letter_gaps_examples(text):
    assert _pii_text.join_letter_gaps(text) == _old(text)


def test_detection_of_letter_gap_phones_is_unchanged():
    for text in ("07x45y23z11w90", "rappel 06 a 45 b 23 c 11 d 90"):
        clear_detection_cache()
        assert detect_pii(text) is True


# -- egress: data bounded ----------------------------------------------------------------------


def _cfg() -> dict:
    return {
        "name": "llm-step",
        "net": {
            "places": ["p0", "done", "failed"],
            "initial": {"p0": 1},
            "terminal": ["done", "failed"],
            "success": ["done"],
            "transitions": {
                "s0": {
                    "pre": {"p0": 1},
                    "post": {"done": 1},
                    "executor": "llm",
                    "on_failure": "f0",
                },
                "f0": {"pre": {"p0": 1}, "post": {"failed": 1}},
            },
        },
        "executors": {"llm": {"type": "echo"}},
        "humans": {"default": {"type": "approve_all", "trial_only": True}},
    }


def test_egress_content_is_bounded():
    assert 20000 <= egress.EGRESS_MAX_CHARS <= 2_000_000
    calls: list[str] = []

    def detector(text: str) -> bool:
        calls.append(text)
        return False

    guard = egress.EgressGuard({"pii": detector})
    assert guard("x" * egress.EGRESS_MAX_CHARS) == ()
    assert guard("x" * (egress.EGRESS_MAX_CHARS + 1)) == (egress.TOO_LONG,)
    assert len(calls) == 1  # the detectors do not even run beyond the bound


def test_a_huge_data_blocks_the_llm_call_quickly():
    sent: list = []

    def llm(task):
        sent.append(task)
        return "ok"

    blob = "6a " * (egress.EGRESS_MAX_CHARS // 3 + 10)
    with pd.Orchestrator(_cfg(), executors={"llm": llm}) as orchestrator:
        started = time.perf_counter()
        result = orchestrator.run("Bonjour", data={"blob": blob})
        elapsed = time.perf_counter() - started
    assert sent == []
    assert result.final_state == "failed"
    assert any("EgressBlocked" in e and egress.TOO_LONG in e for e in result.errors), result.errors
    assert elapsed < 2.0


def test_a_data_within_the_bound_is_still_checked():
    sent: list = []

    def llm(task):
        sent.append(task)
        return "ok"

    with pd.Orchestrator(_cfg(), executors={"llm": llm}) as orchestrator:
        result = orchestrator.run("Bonjour", data={"mail": "jean.dupont@exemple.fr"})
    assert sent == [] and result.final_state == "failed"
    with pd.Orchestrator(_cfg(), executors={"llm": llm}) as orchestrator:
        assert orchestrator.run("Bonjour", data={"n": "6a " * 2000}).final_state == "done"
