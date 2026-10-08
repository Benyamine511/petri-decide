"""Sémantique d'un pas : priorités, lots parallèles, décisions, fin propre."""

import pytest

from petri_decide.net import (
    BudgetPair,
    DecisionSite,
    Kind,
    Net,
    Transition,
    consume,
    next_step,
    produce,
    route_options,
)


def t(name, pre, post, kind=Kind.PLAIN, order=0, **kw):
    return Transition(name=name, pre=pre, post=post, kind=kind, order=order, **kw)


def test_consume_and_produce_are_pure():
    marking = {"a": 1, "b": 0}
    assert consume(marking, {"a": 1}) == {"a": 0, "b": 0}
    assert produce(marking, {"b": 2}) == {"a": 1, "b": 2}
    with pytest.raises(ValueError, match="not enough tokens"):
        consume(marking, {"b": 1})
    assert marking == {"a": 1, "b": 0}


def test_priority_wins_then_declaration_order():
    net = Net(
        places=["s", "x", "y", "z"],
        transitions=[
            t("low", {"s": 1}, {"x": 1}, order=0),
            t("high", {"s": 1}, {"y": 1}, order=1, priority=5),
            t("high_late", {"s": 1}, {"z": 1}, order=2, priority=5),
        ],
        initial={"s": 1},
        terminal=["x", "y", "z"],
    )
    step = next_step(net, net.initial_marking())
    assert step is not None
    assert [x.name for x in step.batch] == ["high"]


def _two_executors(parallel=True, shared=False):
    second_input = "a" if shared else "b"
    return Net(
        places=["a", "b", "x", "y"],
        transitions=[
            t("e1", {"a": 1}, {"x": 1}, Kind.EXECUTE, 0, executor="w"),
            t("e2", {second_input: 1}, {"y": 1}, Kind.EXECUTE, 1, executor="w"),
        ],
        initial={"a": 2, "b": 1},
        terminal=["x"],
        parallel=parallel,
    )


def test_independent_executors_form_one_batch():
    net = _two_executors()
    assert [x.name for x in next_step(net, net.initial_marking()).batch] == ["e1", "e2"]


def test_batching_can_be_disabled():
    net = _two_executors(parallel=False)
    assert [x.name for x in next_step(net, net.initial_marking()).batch] == ["e1"]


def test_executors_sharing_an_input_are_not_batched():
    net = _two_executors(shared=True)
    assert [x.name for x in next_step(net, net.initial_marking()).batch] == ["e1"]


def test_plain_transitions_are_never_batched():
    net = Net(
        places=["a", "b", "x", "y"],
        transitions=[
            t("e1", {"a": 1}, {"x": 1}, Kind.EXECUTE, 0, executor="w"),
            t("p", {"b": 1}, {"y": 1}, Kind.PLAIN, 1),
        ],
        initial={"a": 1, "b": 1},
        terminal=["x"],
    )
    assert [x.name for x in next_step(net, net.initial_marking()).batch] == ["e1"]


def test_decision_has_precedence_and_none_when_quiescent():
    site = DecisionSite("p", "s", ("r1",), "fb")
    net = Net(
        places=["s", "x", "w"],
        transitions=[
            t("r1", {"s": 1}, {"x": 1}, Kind.ROUTE, 0),
            t("fb", {"s": 1}, {"x": 1}, Kind.ROUTE, 1),
            t("other", {"w": 1}, {"x": 1}, Kind.PLAIN, 2, priority=99),
        ],
        initial={"s": 1, "w": 1},
        terminal=["x"],
        sites=[site],
    )
    assert next_step(net, net.initial_marking()).site == site
    assert next_step(net, {"s": 0, "x": 1, "w": 0}) is None


def test_route_options_fall_back_when_label_is_not_enabled():
    site = DecisionSite("p", "s", ("r1",), "fb", "err")
    net = Net(
        places=["s", "budget", "x"],
        transitions=[
            t("r1", {"s": 1, "budget": 1}, {"x": 1}, Kind.ROUTE, 0),
            t("fb", {"s": 1}, {"x": 1}, Kind.ROUTE, 1),
            t("err", {"s": 1}, {"x": 1}, Kind.ROUTE, 2),
        ],
        initial={"s": 1},
        terminal=["x"],
        sites=[site],
    )
    names = lambda m: [x.name for x in route_options(net, site, m)]  # noqa: E731
    assert names({"s": 1, "budget": 0, "x": 0}) == ["fb", "err"]
    assert names({"s": 1, "budget": 1, "x": 0}) == ["r1", "fb", "err"]


def test_alternatives_of_each_role():
    execute = t(
        "e",
        {"a": 1},
        {"b": 1},
        Kind.EXECUTE,
        executor="w",
        outcomes={"x": "alt_x"},
        on_failure="alt_f",
    )
    assert execute.alternatives() == ("e", "alt_x", "alt_f")
    approve = t("ok", {"r": 1}, {"d": 1}, Kind.APPROVE, reject="ko")
    assert approve.alternatives() == ("ok", "ko")
    assert t("p", {"a": 1}, {}).alternatives() == ("p",)


def test_final_state_requires_a_single_terminal_token_and_no_stray_tokens():
    net = Net(
        places=["done", "pool", "used", "stray"],
        transitions=[t("x", {"stray": 1}, {"done": 1})],
        initial={},
        terminal=["done"],
        budgets=[BudgetPair("pool", "used")],
    )
    assert net.is_final({"done": 1, "pool": 3, "used": 0, "stray": 0})
    assert not net.is_final({"done": 1, "pool": 0, "used": 0, "stray": 1})
    assert not net.is_final({"done": 2, "pool": 0, "used": 0, "stray": 0})
    assert net.final_state({"done": 1, "pool": 0, "used": 0, "stray": 0}) == "done"
    assert net.final_state({"done": 0, "pool": 0, "used": 0, "stray": 0}) is None
