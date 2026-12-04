"""0.6.0, round 3b (SecOps R3-B, RevueCode R3-N2, R3-N3): opaque objects close the guard.

The guard serialized an object it did not know with ``str(value)``: a plain object
(``<Client object at 0x...>``), an object with ``__slots__`` or private attributes, or a
``__str__`` that hides its content let personal data reach the next executor, which can
read the attributes. The guard now reads the attributes (``__dict__``, private ones
included, and ``__slots__``) with a depth limit and cycle detection, and refuses
(fail-closed, flag ``uninspectable``) what it cannot read: an object without readable
state, an iterator, content nested too deep. A failure while building the content blocks
too, instead of crashing the run. Personal data split into the scalar items of a list
(R3-N3) is also checked joined by spaces.
"""

from __future__ import annotations

import dataclasses
import datetime
import decimal
import enum
import json
import pathlib
import uuid

import pytest

from petri_decide import Orchestrator
from petri_decide.execution import egress
from petri_decide.execution.egress import EgressGuard, serialize_data
from petri_decide.routing.detectors import detect_pii
from test_fail_closed_and_egress_text import _config, _view

EMAIL = "jean.dupont@exemple.fr"
GUARD = EgressGuard({"pii": detect_pii})
# Read from the module so that, before the fix, the tests fail on their assertion rather
# than on an import (Tests R3: a red test for a real reason).
UNINSPECTABLE = getattr(egress, "UNINSPECTABLE", "uninspectable")


def egress_flags(guard, executor, view):
    check = getattr(egress, "egress_flags", None)
    if check is None:  # before round 3b: the content was built then checked
        return guard(egress.outgoing_text(executor, view))
    return check(guard, executor, view)


class Weird:
    def __init__(self, value):
        self._v = value

    def __str__(self):
        return "<Weird>"

    __repr__ = __str__


class Slotted:
    __slots__ = ("__secret", "public")

    def __init__(self, value):
        self.__secret = value
        self.public = "rien"


class Client:
    def __init__(self, email):
        self.email = email


@dataclasses.dataclass
class Holder:
    inner: object


class Masked:
    """Content only reachable through a property: nothing readable in the instance."""

    __slots__ = ()

    @property
    def email(self):
        return EMAIL


class Color(enum.Enum):
    RED = "rouge"


def _function(sent):
    def analyze(task):
        sent.append(task)
        return "ok"

    return analyze


def _run(data):
    sent: list = []
    orch = Orchestrator(_config(), executors={"llm": _function(sent)}, audit_key_env=None)
    return sent, orch.run("Compare les offres A et B", data=data)


@pytest.mark.parametrize(
    "value",
    [Weird(EMAIL), Slotted(EMAIL), Client(EMAIL), Holder(Weird(EMAIL)), [Weird(EMAIL)]],
    ids=["private-attribute", "slots-mangled", "plain-object", "dataclass-of-opaque", "list"],
)
def test_an_object_hiding_personal_data_is_read_and_blocked(value):
    assert EMAIL in serialize_data({"x": value})
    sent, result = _run({"x": value})
    assert sent == [] and "llm_failed" in result.path
    assert any("EgressBlocked" in error for error in result.errors)


def test_the_same_objects_without_personal_data_go_out():
    sent, result = _run({"x": Weird("offre B"), "y": Slotted("offre A"), "z": Client("n/a")})
    assert len(sent) == 1 and "llm_failed" not in result.path


@pytest.mark.parametrize(
    "value",
    [Masked(), iter([EMAIL]), (c for c in [EMAIL])],
    ids=["no-readable-state", "iterator", "generator"],
)
def test_an_uninspectable_object_blocks(value):
    assert egress_flags(GUARD, object(), _view(data={"x": value})) == (UNINSPECTABLE,)
    sent, result = _run({"x": value})
    assert sent == [] and "llm_failed" in result.path
    assert any(UNINSPECTABLE in error for error in result.errors)


def test_content_nested_beyond_the_limit_blocks():
    deep: list = []
    node = deep
    for _ in range(100):
        node.append([])
        node = node[0]
    assert egress_flags(GUARD, object(), _view(data={"x": deep})) == (UNINSPECTABLE,)


def test_a_cycle_is_read_once_and_does_not_crash():
    clean: dict = {"offre": "B"}
    clean["self"] = clean
    assert egress_flags(GUARD, object(), _view(data={"x": clean})) == ()
    leaking: dict = {"mail": EMAIL}
    leaking["self"] = leaking
    assert egress_flags(GUARD, object(), _view(data={"x": leaking})) == ("pii",)
    sent, result = _run({"x": clean})  # the task view no longer hits RecursionError
    assert len(sent) == 1 and "llm_failed" not in result.path


def test_a_uuid_is_written_as_text():
    assert "12345678-1234-5678-1234-567812345678" in serialize_data(
        {"x": uuid.UUID("12345678-1234-5678-1234-567812345678")}
    )


def test_a_failing_outgoing_text_blocks_instead_of_crashing():
    class Broken:
        def outgoing_text(self, view):
            raise RuntimeError("boom")

    assert egress_flags(GUARD, Broken(), _view()) == (UNINSPECTABLE,)


@pytest.mark.parametrize(
    ("value", "written"),
    [
        (datetime.date(2026, 12, 4), "2026-12-04"),
        (decimal.Decimal("12.50"), "12.50"),
        (pathlib.PurePosixPath("/tmp/rapport.txt"), "/tmp/rapport.txt"),
        (Color.RED, "rouge"),
        (bytearray(b"abc"), "abc"),
        (object(), "object"),
    ],
)
def test_known_value_types_are_written_faithfully_and_go_out(value, written):
    assert written in serialize_data({"x": value})
    assert egress_flags(GUARD, object(), _view(data={"x": value})) == ()


def test_object_keys_are_read_too():
    text = serialize_data({Weird(EMAIL): 1})
    assert EMAIL in text
    json.loads(text.splitlines()[0])  # the JSON line stays valid


@pytest.mark.parametrize(
    "items",
    [
        ["06", "12", "34", "56", "78"],
        ("06", "12", "34", "56", "78"),
        ["FR76", "3000", "6000", "0112", "3456", "7890", "189"],
    ],
)
def test_personal_data_split_into_list_items_is_checked_joined(items):
    assert egress_flags(GUARD, object(), _view(data={"x": items})) == ("pii",)


def test_security_documents_the_opaque_object_rule():
    text = (pathlib.Path(__file__).resolve().parents[1] / "SECURITY.md").read_text("utf-8")
    assert "`uninspectable`" in text
    assert "__slots__" in text
