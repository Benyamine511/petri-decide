"""C1: a label forbidden by an active constraint can never be the chosen route.

In 0.3.0, constraints were applied one after the other: a constraint could redirect mass
to a label that a previous constraint had just forbidden (for example
``complexe → humain`` then ``simple → complexe`` on the ``pii`` flag: a text with an
e-mail address went to the LLM).
"""

from __future__ import annotations

import dataclasses
import itertools

import pytest

from helpers import TEMPLATE, FixedRouter, load_yaml
from petri_decide import ConfigError, Orchestrator, load_config
from petri_decide.routing import Constraint, DecisionGate, DecisionPoint, LabelSpec

LABELS = (LabelSpec("a", "ta"), LabelSpec("b", "tb"), LabelSpec("h", "th"))
NAMES = ("a", "b", "h")
# Test detectors: the flag is raised if the keyword appears in the text.
DETECTORS = {"pii": lambda text: "PII" in text, "f2": lambda text: "F2" in text}
TEXTS = {(): "rien", ("pii",): "PII", ("f2",): "F2", ("pii", "f2"): "PII F2"}


def make_gate(probabilities, constraints, tau=0.6, labels=LABELS, conformal=None):
    point = DecisionPoint(
        name="p",
        source="s",
        labels=labels,
        fallback="fb",
        error="err",
        tau=tau,
        detectors=("pii", "f2"),
        constraints=tuple(constraints),
        conformal=conformal,
    )
    return DecisionGate(point, FixedRouter(probabilities), DETECTORS)


def forbidden_by(constraints, flags):
    return {label for c in constraints if c.when in flags for label in c.forbid}


# -- cases from the analysis report (r01) ----------------------------------------------


def test_chained_redirect_cannot_resurrect_a_forbidden_label():
    """complexe→humain then simple→complexe: complexe stays forbidden (case r01, variant 3)."""
    constraints = (Constraint("pii", ("b",), "h"), Constraint("pii", ("a",), "b"))
    d = make_gate({"a": 0.7, "b": 0.2, "h": 0.1}, constraints).decide("PII")
    assert d.label != "b" and d.transition != "tb"
    assert d.probabilities["a"] == 0.0 and d.probabilities["b"] == 0.0


def test_redirect_to_a_label_forbidden_by_an_earlier_constraint():
    """humain→simple then complexe→humain: humain stays forbidden (case r01, variant 1)."""
    constraints = (Constraint("pii", ("h",), "a"), Constraint("pii", ("b",), "h"))
    d = make_gate({"a": 0.05, "b": 0.9, "h": 0.05}, constraints).decide("PII")
    assert d.label != "h" and d.transition != "th"
    assert d.probabilities["h"] == 0.0 and d.probabilities["b"] == 0.0
    # The mass of "b" can only go to an allowed label: it is removed.
    assert d.probabilities["a"] == pytest.approx(0.1)
    assert d.transition == "fb"


def test_tau_zero_with_null_probabilities_never_selects_a_forbidden_label():
    """tau = 0 and all probabilities zero: the first (forbidden) label does not come out."""
    d = make_gate({"a": 0.0, "b": 0.0, "h": 0.0}, [Constraint("pii", ("a",))], tau=0.0).decide(
        "PII"
    )
    assert d.label != "a" and d.transition != "ta"


@pytest.mark.parametrize(
    "labels", [LABELS, (LabelSpec("a", "ta", tau=0.0), LabelSpec("b", "tb"), LabelSpec("h", "th"))]
)
def test_null_probability_never_routes_automatically(labels):
    """tau = 0 (global or per label) and zero probabilities: fallback, not an arbitrary label.

    Variant r01: with "simple" forbidden, the version that only fixed the constraints chose
    the first allowed label ("complexe", hence the LLM) with p = 0.
    """
    zero = {"a": 0.0, "b": 0.0, "h": 0.0}
    tau = 0.0 if labels is LABELS else 0.6
    assert make_gate(zero, (), tau=tau, labels=labels).decide("rien").transition == "fb"
    forbid_first = [Constraint("pii", ("a",))]
    d = make_gate(zero, forbid_first, tau=tau, labels=labels).decide("PII")
    assert (d.transition, d.label) == ("fb", None)


def test_sweep_tau_does_not_count_null_probabilities_as_routed():
    from petri_decide.routing import LabeledSample, sweep_tau

    gate = make_gate({"a": 0.0, "b": 0.0, "h": 0.0}, ())
    (row,) = sweep_tau(gate, [LabeledSample("x", "a")], taus=(0.0,))
    assert row.coverage == 0.0


def test_all_labels_forbidden_goes_to_fallback():
    constraints = (Constraint("pii", ("a", "b")), Constraint("f2", ("h",)))
    d = make_gate({"a": 0.5, "b": 0.3, "h": 0.2}, constraints, tau=0.0).decide("PII F2")
    assert (d.transition, d.label) == ("fb", None)


def test_mass_of_a_label_forbidden_twice_is_moved_once():
    """A label forbidden by two constraints: its mass is transferred only once."""
    constraints = (Constraint("pii", ("a",), "b"), Constraint("f2", ("a",), "h"))
    d = make_gate({"a": 0.6, "b": 0.2, "h": 0.2}, constraints).decide("PII F2")
    assert d.probabilities == pytest.approx({"a": 0.0, "b": 0.8, "h": 0.2})
    assert sum(d.probabilities.values()) <= 1.0 + 1e-9


def test_end_to_end_email_never_reaches_the_llm_even_if_the_loader_is_bypassed():
    """Scenario r01 (variant 3) end to end, configuration injected without validation."""
    config = load_config(TEMPLATE)
    point = dataclasses.replace(
        config.points[0],
        constraints=(
            Constraint("pii", ("complexe",), "humain"),
            Constraint("pii", ("simple",), "complexe"),
        ),
    )
    config = dataclasses.replace(config, points=(point,))
    seen: list[str] = []
    orch = Orchestrator(config, executors={"llm": lambda task: seen.append(task.text) or "ok"})
    result = orch.run("Résume le dossier de jean.dupont@exemple.fr")
    decision = result.decisions[0]
    assert decision.flags == ("pii",)
    assert decision.label != "complexe" and "route_llm" not in result.path
    assert seen == []


def test_final_guard_sends_a_forbidden_label_to_fallback():
    """Final safeguard: even if the selection produced a forbidden label, it is refused."""
    from petri_decide.routing.gate import FORBIDDEN_LABEL, Decision, _enforce_forbidden

    leaked = Decision.route(
        "p",
        "ta",
        label="a",
        score=0.9,
        reason="confident",
        probabilities={"a": 0.9},
        flags=("pii",),
        content_hash="sha256:x",
    )
    guarded = _enforce_forbidden(leaked, frozenset({"a"}), "fb")
    assert (guarded.transition, guarded.label) == ("fb", None)
    assert guarded.reason == f"confident+{FORBIDDEN_LABEL}"
    assert _enforce_forbidden(leaked, frozenset({"b"}), "fb") is leaked


# -- property: exhaustive grid -------------------------------------------------------

_GRID = [
    {"a": i / 2, "b": j / 2, "h": k / 2}
    for i, j, k in itertools.product(range(3), repeat=3)
    if i + j + k <= 2
] + [
    {"a": 0.7, "b": 0.2, "h": 0.1},
    {"a": 0.1, "b": 0.7, "h": 0.2},
    {"a": 0.2, "b": 0.1, "h": 0.7},
    {"a": 0.34, "b": 0.33, "h": 0.33},
]
_FORBIDS = [s for r in (1, 2) for s in itertools.combinations(NAMES, r)]
_SINGLE = [
    Constraint(when, forbid, redirect)
    for when in ("pii", "f2")
    for forbid in _FORBIDS
    for redirect in (None, *NAMES)
]
_CONSTRAINT_SETS = [(c,) for c in _SINGLE] + list(itertools.permutations(_SINGLE, 2))


def _check_never_forbidden(tau, conformal=None, labels=LABELS):
    transitions = {label.name: label.transition for label in labels}
    checked = 0
    for constraints in _CONSTRAINT_SETS:
        for probabilities in _GRID:
            gate = make_gate(
                probabilities, constraints, tau=tau, labels=labels, conformal=conformal
            )
            for flags, text in TEXTS.items():
                forbidden = forbidden_by(constraints, flags)
                d = gate.decide(text)
                context = (constraints, probabilities, flags, d)
                assert d.label not in forbidden, context
                allowed_transitions = {transitions[n] for n in NAMES if n not in forbidden}
                assert d.transition in allowed_transitions | {"fb"}, context
                assert all(d.probabilities[n] == 0.0 for n in forbidden), context
                assert sum(d.probabilities.values()) <= 1.0 + 1e-9, context
                checked += 1
    assert checked == len(_CONSTRAINT_SETS) * len(_GRID) * len(TEXTS)


@pytest.mark.parametrize("tau", [0.0, 0.3, 0.6])
def test_property_forbidden_label_is_never_the_route_with_tau(tau):
    """For every combination (1 or 2 constraints, flags, probabilities), no label
    forbidden by an active constraint is chosen, nor its transition."""
    _check_never_forbidden(tau)


# -- validation at load time -----------------------------------------------------------


def _template_with(constraints, detectors=("pii",)):
    raw = load_yaml(TEMPLATE)
    raw["routing"]["detectors"] = list(detectors)
    raw["routing"]["constraints"] = constraints
    return raw


@pytest.mark.parametrize(
    ("constraints", "detectors"),
    [
        # Same flag, order r01 variant 3.
        (
            [
                {"when": "pii", "forbid": ["complexe"], "redirect": "humain"},
                {"when": "pii", "forbid": ["simple"], "redirect": "complexe"},
            ],
            ("pii",),
        ),
        # Same flag, order r01 variant 1 (redirect to a label forbidden higher up).
        (
            [
                {"when": "pii", "forbid": ["humain"], "redirect": "simple"},
                {"when": "pii", "forbid": ["complexe"], "redirect": "humain"},
            ],
            ("pii",),
        ),
        # Different flags: two detectors can be raised on the same text.
        (
            [
                {"when": "pii", "forbid": ["complexe"], "redirect": "humain"},
                {"when": "secret", "forbid": ["humain"]},
            ],
            ("pii", "secret"),
        ),
        # Redirect to a label forbidden by the constraint itself.
        ([{"when": "pii", "forbid": ["complexe"], "redirect": "complexe"}], ("pii",)),
    ],
)
def test_loader_rejects_redirect_to_a_label_that_can_be_forbidden(constraints, detectors):
    with pytest.raises(ConfigError, match=r"redirect"):
        load_config(_template_with(constraints, detectors))


def test_loader_accepts_compatible_constraints():
    config = load_config(
        _template_with(
            [
                {"when": "pii", "forbid": ["complexe"], "redirect": "humain"},
                {"when": "secret", "forbid": ["simple", "complexe"], "redirect": "humain"},
                {"when": "secret", "forbid": ["simple"]},
            ],
            ("pii", "secret"),
        )
    )
    assert len(config.points[0].constraints) == 3
