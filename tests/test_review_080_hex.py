"""0.8.0.dev0 reviews (SecOps S8-1, Tests R8-2, RevueCode RC-07): B4 hex decoding.

The first B4 fix decoded a hex run only if *every* byte was printable UTF-8 and only for
contiguous, space or colon separated pairs: one control byte (``\\x00``, ``\\x01``, a
trailing ``ff``), a ``-``/``,``/newline/tab separator, ``0x`` before each byte (a C
array), an odd leading nibble, UTF-16, a double encoding (hex of hex, base64 of hex) or a
domain alone in hex was enough to send an e-mail to the LLM.

Now: the printable parts of a decoded run are read (control and invalid bytes become
separators), common separators and per-byte ``0x``/``\\x`` prefixes are accepted, both
nibble alignments of an odd run are tried, UTF-16 LE/BE is tried when a byte out of two is
NUL, decodings are applied twice (hex of hex, base64 of hex), and a run is also replaced in
its context (``jean@<hex domain>``). Hashes, UUIDs and random bytes stay unflagged, and the
scan stays linear.
"""

from __future__ import annotations

import base64
import hashlib
import random
import time
import uuid
from typing import Any

import pytest

import petri_decide as pd
from petri_decide.routing._pii_text import hex_decoded_chunks
from petri_decide.routing.detectors import _detect_text, clear_detection_cache, detect_pii

EMAIL = "jean.dupont@example.fr"
PHONE = "06 47 20 93 18"


def _hex(data: str | bytes, sep: str = "", prefix: str = "") -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return sep.join(f"{prefix}{byte:02x}" for byte in raw)


@pytest.fixture(autouse=True)
def _no_cache():
    clear_detection_cache()
    yield
    clear_detection_cache()


@pytest.mark.parametrize(
    "payload",
    [
        _hex(EMAIL + "\x01"),
        _hex("\x00" + EMAIL),
        _hex(EMAIL) + "ff",
        _hex(b"\xff\xfe" + EMAIL.encode() + b"\x00\x00"),
        _hex(EMAIL, "-"),
        _hex(EMAIL, ","),
        _hex(EMAIL, ", "),
        _hex(EMAIL, "\n"),
        _hex(EMAIL, "\t"),
        _hex(EMAIL, "  "),
        _hex(EMAIL, " ", "0x"),
        "{" + _hex(EMAIL, ", ", "0x") + "}",
        _hex(EMAIL, "", "\\x"),
        "f" + _hex(EMAIL),  # odd leading nibble
        _hex(EMAIL.encode("utf-16-le")),
        _hex(EMAIL.encode("utf-16-be")),
        _hex(_hex(EMAIL)),  # hex of hex
        base64.b64encode(_hex(EMAIL).encode()).decode(),  # base64 of hex
        "jean.dupont@" + _hex("example.fr"),  # domain alone, in context
        "g" + _hex(EMAIL),  # glued to a letter that is not a hex digit
        _hex("tel " + PHONE + "\x00"),
        _hex("a@b.fr"),  # 6 bytes, the shortest run read
        _hex("a@b.fr", " "),
    ],
    ids=[
        "trailing-01",
        "leading-00",
        "trailing-ff",
        "bom-and-nul-padding",
        "dash",
        "comma",
        "comma-space",
        "newline",
        "tab",
        "double-space",
        "0x-per-byte",
        "c-array",
        "backslash-x",
        "odd-nibble",
        "utf16le",
        "utf16be",
        "hex-of-hex",
        "base64-of-hex",
        "domain-in-context",
        "glued-letter",
        "phone-nul",
        "six-bytes",
        "six-bytes-spaced",
    ],
)
def test_hex_variants_of_pii_are_detected(payload: str):
    assert detect_pii(payload), payload


def test_printable_parts_of_a_run_are_decoded():
    decoded = list(hex_decoded_chunks(_hex("\x00\x01" + EMAIL + "\x02\xff")))
    assert any(EMAIL in chunk for chunk in decoded), decoded


@pytest.mark.parametrize(
    "payload",
    [
        hashlib.sha256(b"x").hexdigest(),
        "0x" + hashlib.sha256(b"x").hexdigest(),
        hashlib.sha1(b"commit").hexdigest(),
        hashlib.md5(b"y").hexdigest(),
        str(uuid.UUID(int=12345678901234567890)),
        _hex("hello world, nothing personal here", "-"),
        "les valeurs 12, 25, 47, 63, 88 et 91 sont dans le tableau",
    ],
    ids=["sha256", "0x-sha256", "sha1", "md5", "uuid", "dashed-plain-text", "numbers"],
)
def test_hex_without_pii_is_not_flagged(payload: str):
    assert not detect_pii(payload)


def test_random_hashes_uuids_and_bytes_stay_unflagged():
    rng = random.Random(20261211)
    values = [hashlib.sha256(rng.randbytes(16)).hexdigest() for _ in range(1000)]
    values += ["0x" + hashlib.sha256(rng.randbytes(16)).hexdigest() for _ in range(500)]
    values += [hashlib.sha1(rng.randbytes(16)).hexdigest() for _ in range(500)]
    values += [hashlib.md5(rng.randbytes(16)).hexdigest() for _ in range(500)]
    values += [str(uuid.UUID(int=rng.getrandbits(128), version=4)) for _ in range(500)]
    values += [rng.randbytes(20).hex() for _ in range(500)]
    flagged = [value for value in values if detect_pii(value)]
    assert flagged == []
    # Separated random bytes: a few already look like phone numbers without any decoding
    # (pre-existing, identical in 0.7.1, SecOps S8-11); the decoding itself adds none.
    spaced = [_hex(rng.randbytes(16), rng.choice([" ", ":", "-", ","])) for _ in range(2000)]
    decoded = [v for v in spaced if any(_detect_text(c) for c in hex_decoded_chunks(v))]
    assert decoded == []


@pytest.mark.parametrize(
    "text",
    [
        "6a " * 70_000 + "g",
        "6a-" * 70_000 + "zz",
        "0x6a," * 50_000 + "0x",
        "0x" * 100_000,
        "6" * 200_001,
        "a " * 100_000,
    ],
    ids=["spaced-then-letter", "dashed", "c-array", "prefixes", "odd-digits", "single-nibbles"],
)
def test_hex_scan_is_linear(text: str):
    started = time.perf_counter()
    for _ in hex_decoded_chunks(text):
        pass
    assert time.perf_counter() - started < 2.0


def _llm(calls: list[Any]) -> Any:
    def executor(task: Any) -> str:
        calls.append(task)
        return "ok"

    executor.sends_to_llm = True
    return executor


@pytest.mark.parametrize(
    "payload",
    [
        _hex(EMAIL + "\x00"),
        _hex(EMAIL, "-"),
        _hex(EMAIL, ",", "0x"),
        _hex(EMAIL.encode("utf-16-le")),
    ],
    ids=["trailing-00", "dash", "c-array", "utf16le"],
)
def test_egress_guard_blocks_the_variants_before_the_llm(payload: str):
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
        result = orchestrator.run(payload)
    assert calls == []
    assert result.final_state == "failed"
    assert any("EgressBlocked" in error for error in result.errors), result.errors


# -- documentation (S8-8, RC-06, RC-07) ------------------------------------------------------

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]


def test_security_md_lists_the_hex_forms_covered_and_not_covered():
    text = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "hexadecimal text is decoded since 0.8.0 —" not in text  # the claim without limit
    section = text.split("### Hexadecimal text", 1)[1].split("\n## ", 1)[0]
    for covered in ("control byte", "`0x`", "UTF-16", "hex of hex", "base64 of hex"):
        assert covered in section, covered
    assert "Not covered" in section
    for missed in ("hexdump", "base32", "split"):
        assert missed in section, missed


def test_routing_md_no_longer_says_hex_is_not_spotted():
    text = (ROOT / "docs" / "routing.md").read_text(encoding="utf-8")
    assert "value encoded in hexadecimal, base32" not in text
    assert "SECURITY.md#hexadecimal-text" in text
