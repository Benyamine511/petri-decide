"""Round 3b: edge cases of the code added in this round (coverage kept at 100 %)."""

from __future__ import annotations

from collections import namedtuple

from petri_decide.execution.egress import serialize_data
from petri_decide.execution.task import Task, freeze

Point = namedtuple("Point", "x y")


class _Partly:
    __slots__ = ("__weakref__", "set_one", "unset_one")

    def __init__(self):
        self.set_one = "c.martin@domaine-test.org"


def test_unset_and_weakref_slots_are_skipped():
    text = serialize_data({"x": _Partly()})
    assert "set_one" in text and "unset_one" not in text and "__weakref__" not in text


def test_a_named_tuple_is_copied_as_an_object_by_the_task_view():
    frozen = freeze((Point(1, 2), [Point(3, 4)]))
    assert frozen[0] == Point(1, 2) and isinstance(frozen[0], Point)
    view, _ = Task(run_id="r", text="t", data={"p": Point(5, 6)}).view("t", 1)
    assert view.data["p"] == Point(5, 6)
