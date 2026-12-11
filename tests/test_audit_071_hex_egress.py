"""B4 (full-framework audit of the published 0.7.1): a hexadecimal-encoded e-mail passed
the egress guard, while base64, HTML entities, escapes, homoglyphs, zero-width and
fullwidth forms were caught. Hex runs of 32 characters or more were removed as
"hashes" before any decoding (round 3b), so the encoded address was never read.

Fixed in 0.8.0.dev0: hex runs (contiguous, ``0x``-prefixed, or byte pairs separated by a
space or a colon) are decoded; only a decoding that is printable UTF-8 text *and* trips
a ``pii`` rule flags. Hashes, UUIDs, commit SHAs and MAC addresses stay unflagged.
"""

from __future__ import annotations

import hashlib
import random
import uuid
from typing import Any

import pytest

import petri_decide as pd
from petri_decide.routing.detectors import detect_pii

EMAIL = "jean.dupont@example.fr"
PHONE = "06 47 20 93 18"


def _hex(text: str) -> str:
    return text.encode("utf-8").hex()


@pytest.mark.parametrize(
    "payload",
    [
        _hex(EMAIL),
        _hex(EMAIL).upper(),
        "0x" + _hex(EMAIL),
        " ".join(f"{b:02x}" for b in EMAIL.encode()),
        ":".join(f"{b:02x}" for b in EMAIL.encode()),
        f"contact (hex) : {_hex(EMAIL)} merci",
        _hex(f"Appelez le {PHONE}"),
        _hex("écrire à " + EMAIL),  # UTF-8 multibyte
    ],
    ids=["plain", "upper", "0x", "spaced", "colons", "in-sentence", "phone", "utf8"],
)
def test_hex_encoded_pii_is_detected(payload: str):
    assert detect_pii(payload)


@pytest.mark.parametrize(
    "payload",
    [
        hashlib.sha256(b"x").hexdigest(),
        hashlib.sha1(b"commit").hexdigest(),
        hashlib.md5(b"y").hexdigest(),
        str(uuid.UUID(int=12345678901234567890)),
        "aa:bb:cc:dd:ee:ff",
        _hex("hello world, nothing personal here"),
        "commit 1418f69d0b36a8c1c31fd0e1f9378fac4b2dd610 on main",
    ],
    ids=["sha256", "sha1", "md5", "uuid", "mac", "hex-plain-text", "git-sha"],
)
def test_hex_without_pii_is_not_flagged(payload: str):
    assert not detect_pii(payload)


def test_random_hashes_and_uuids_stay_unflagged():
    rng = random.Random(20261211)
    values = [hashlib.sha256(rng.randbytes(16)).hexdigest() for _ in range(1000)]
    values += [str(uuid.UUID(int=rng.getrandbits(128))) for _ in range(500)]
    values += [rng.randbytes(20).hex() for _ in range(500)]
    flagged = [value for value in values if detect_pii(value)]
    assert flagged == []


def _llm(calls: list[Any]) -> Any:
    def executor(task: Any) -> str:
        calls.append(task)
        return "ok"

    executor.sends_to_llm = True
    return executor


def test_egress_guard_blocks_a_hex_encoded_email_before_the_llm():
    cfg = {
        "name": "hex",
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
    }
    calls: list[Any] = []
    with pd.Orchestrator(cfg, executors={"llm": _llm(calls)}) as orchestrator:
        result = orchestrator.run(_hex(EMAIL))
    assert calls == []
    assert result.final_state == "failed"
    assert any("EgressBlocked" in error for error in result.errors), result.errors
