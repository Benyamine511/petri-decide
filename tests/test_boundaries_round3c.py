"""0.6.0, round 3c (Tests, targeted mutation of egress and detectors): boundaries fixed.

Mutants that survived in ``execution/egress.py`` and ``routing/detectors.py`` showed
behaviour no test pinned: how the guard writes Pydantic models, NumPy arrays, a
``__slots__`` string and datetimes, the threshold for joining list items, Corsican NIRs,
the digit-count bounds of international phones, the IBAN lengths 15 and 34, an e-mail
after an SSH/SCP remote, and which line a remote's technical cue is looked for on.
"""

from __future__ import annotations

import datetime
import importlib.util

import pydantic
import pytest

from petri_decide.execution.egress import serialize_data
from petri_decide.routing.detectors import _has_international_phone, detect_pii

EMAIL = "jean.dupont@exemple.fr"


# -- egress: how objects are written --------------------------------------------------


class Contact(pydantic.BaseModel):
    email: str


class FakeArray:
    """Stands for a NumPy array: no stored attribute, content through ``tolist()``."""

    __slots__ = ()

    def tolist(self):
        return [6, 1]

    def __str__(self):
        return "[6 1]"


class OneSlot:
    __slots__ = "mail"  # noqa: PLC0205 (on purpose: a string declares one slot)

    def __init__(self, value):
        self.mail = value


def test_a_pydantic_model_is_written_by_its_dump():
    assert serialize_data({"x": Contact(email=EMAIL)}) == (
        '{"x": {"email": "jean.dupont@exemple.fr"}}\nx.email: jean.dupont@exemple.fr'
    )


def test_an_array_like_is_written_by_tolist():
    assert serialize_data({"n": FakeArray()}).startswith('{"n": [6, 1]}\n')


@pytest.mark.skipif(importlib.util.find_spec("numpy") is None, reason="numpy not installed")
def test_a_numpy_array_is_written_by_tolist():
    import numpy as np

    assert serialize_data({"n": np.array([6, 1])}).startswith('{"n": [6, 1]}\n')


def test_slots_declared_as_a_string():
    assert serialize_data({"x": OneSlot(EMAIL)}) == (
        '{"x": {"mail": "jean.dupont@exemple.fr"}}\nx.mail: jean.dupont@exemple.fr'
    )


def test_a_datetime_is_written_in_iso_format():
    assert serialize_data({"d": datetime.datetime(2024, 1, 2, 3, 4, 5)}) == (
        '{"d": "2024-01-02T03:04:05"}\nd: 2024-01-02T03:04:05'
    )


def test_list_items_are_joined_from_two_items_on():
    assert "a[*]" not in serialize_data({"a": ["x"]})
    assert "b[*]: x y" in serialize_data({"b": ["x", "y"]})


# -- detectors -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("nir", "flagged"),
    [
        ("1 85 04 2A 004 123 40", True),
        ("1 85 04 2A 004 123 41", False),
        ("1 85 04 2B 004 123 67", True),
        ("1 85 04 2B 004 123 68", False),
        ("1 85 04 2A 004 123 67", False),  # the 2B key does not fit a 2A number
    ],
)
def test_corsican_nir_key(nir, flagged):
    assert detect_pii("NIR " + nir) is flagged


@pytest.mark.parametrize(
    ("number", "flagged"),
    [
        ("+1 234 5678", True),  # 8 digits: the minimum with +
        ("+1 234 567", False),
        ("+123 456 789 012 345", True),  # 15 digits: the maximum
        ("+123 456 789 012 3456", False),
        ("0044 123 4567", True),  # 9 digits after 00
        ("0044 123 456", False),
    ],
)
def test_international_phone_digit_bounds(number, flagged):
    assert _has_international_phone("Appel " + number) is flagged


def _iban(country, body):
    number = int("".join(str(int(char, 36)) for char in body + country + "00"))
    return f"{country}{98 - number % 97:02d}{body}"


@pytest.mark.parametrize(
    ("iban", "flagged"),
    [
        (_iban("NO", "93860011817"), True),  # 15 characters, listed country
        (_iban("ZZ", "12345678901"), True),  # 15, country not listed
        (_iban("ZZ", "1234567890"), False),  # 14
        (_iban("ZZ", "1234567890123456789012345678AB"), True),  # 34: the maximum
        (_iban("ZZ", "1234567890123456789012345678ABC"), False),  # 35
    ],
)
def test_iban_lengths(iban, flagged):
    assert detect_pii("Compte " + iban) is flagged


def test_an_email_after_a_remote_is_still_seen():
    assert detect_pii(f"git clone git@github.com:org/repo.git puis écris à {EMAIL}")


def test_the_cue_is_looked_for_on_the_line_of_the_address_only():
    assert detect_pii("x\nrsync data\nécris à jean@exemple.fr:/contact")


def test_trailing_punctuation_after_a_git_path():
    assert not detect_pii("Dépôt : git@github.com:org/repo.git, merci")


def test_the_cue_line_ends_at_the_address_not_at_a_later_line_break():
    assert not detect_pii("rsync : jean@exemple.fr:/contact\nfin")


def test_a_reference_starting_with_00_does_not_hide_a_later_phone():
    assert _has_international_phone("Ref 0021 0043 0065 puis appel +44 20 7946 0958")


def test_an_unset_dataclass_field_is_written_as_none():
    import dataclasses

    @dataclasses.dataclass
    class Partial:
        mail: str
        later: str = dataclasses.field(init=False)

    assert serialize_data({"x": Partial(EMAIL)}).endswith("x.mail: " + EMAIL + "\nx.later: None")
