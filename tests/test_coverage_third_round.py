"""Third round of 0.6.0: edge cases of the code added in this round (coverage kept).

The serialization the egress guard checks (objects of any kind), the number words, the
CSS escapes out of range, markup and escapes together, nested URL encoding, and IBANs
with a wrong format or length.
"""

from __future__ import annotations

import importlib

from petri_decide.execution import egress
from petri_decide.routing import detectors
from petri_decide.routing.detectors import detect_pii, iban_ok


# Round 3b (Tests R3): looked up when a test runs, so that on the second-round tree
# (6aea400) these tests fail on their assertion (AttributeError: the function does not
# exist yet) instead of the whole file failing to import.
def serialize_data(data):
    return egress.serialize_data(data)


def _words_to_digits(words):
    return detectors._words_to_digits(words)


def _text():
    return importlib.import_module("petri_decide.routing._pii_text")


class _BrokenModel:
    def model_dump(self):
        raise RuntimeError("broken")

    def __str__(self):
        return "client jean.dupont@exemple.fr"


class _Opaque:
    def __str__(self):
        return "tel 06 12 34 56 78"


def test_serialize_data_reads_every_kind_of_object():
    text = serialize_data(
        {"model": _BrokenModel(), "raw": b"iban FR76", "opaque": _Opaque(), "n": 7}
    )
    assert "jean.dupont@exemple.fr" in text
    assert "iban FR76" in text
    assert "06 12 34 56 78" in text
    assert detect_pii(text)


def test_serialize_data_stops_at_a_deep_nesting():
    deep: list = ["jean.dupont@exemple.fr"]
    for _ in range(30):
        deep = [deep]
    assert "jean.dupont@exemple.fr" in serialize_data({"deep": deep})


def test_a_second_hundred_starts_a_new_number():
    assert _words_to_digits(["deux", "cent", "cent"]) == "200100"


def test_css_escapes_out_of_range_stay_as_written():
    variants = list(_text().detection_variants("jean\\910000exemple \\D800"))
    assert all("\\910000" in v or "910000" in v for v in variants)
    assert not detect_pii("code \\910000 et \\D800")


def test_markup_and_escapes_together():
    assert detect_pii("jean.dupont<b>\\40</b>exemple.fr")


def test_url_encoding_nested_deeper_than_the_rounds():
    # Three decoding rounds at most: a fourth level of encoding stays encoded.
    assert _text().normalize_for_detection("%2525252540") == "%2540"


def test_iban_with_a_wrong_format_or_length():
    assert not iban_ok("FR76 ABCD")
    assert not iban_ok("FR76 3000 6000 0112 3456 7890 18")  # one digit short for FR


def test_chez_with_an_unknown_domain_and_a_plain_name_is_not_an_address():
    assert not detect_pii("dîner chez marie point zzqq")
