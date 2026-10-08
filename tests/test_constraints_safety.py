"""C1 : un label interdit par une contrainte active ne peut jamais être la route choisie.

Avant 0.3.1, les contraintes étaient appliquées l'une après l'autre : une contrainte
pouvait rediriger de la masse vers un label qu'une contrainte précédente venait
d'interdire (par exemple ``complexe → humain`` puis ``simple → complexe`` sur le
drapeau ``pii`` : un texte avec une adresse e-mail partait au LLM).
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
# Détecteurs de test : le drapeau est levé si le mot-clé apparaît dans le texte.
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


# -- cas du rapport d'analyse (r01) ------------------------------------------------


def test_chained_redirect_cannot_resurrect_a_forbidden_label():
    """complexe→humain puis simple→complexe : complexe reste interdit (cas r01, variante 3)."""
    constraints = (Constraint("pii", ("b",), "h"), Constraint("pii", ("a",), "b"))
    d = make_gate({"a": 0.7, "b": 0.2, "h": 0.1}, constraints).decide("PII")
    assert d.label != "b" and d.transition != "tb"
    assert d.probabilities["a"] == 0.0 and d.probabilities["b"] == 0.0


def test_redirect_to_a_label_forbidden_by_an_earlier_constraint():
    """humain→simple puis complexe→humain : humain reste interdit (cas r01, variante 1)."""
    constraints = (Constraint("pii", ("h",), "a"), Constraint("pii", ("b",), "h"))
    d = make_gate({"a": 0.05, "b": 0.9, "h": 0.05}, constraints).decide("PII")
    assert d.label != "h" and d.transition != "th"
    assert d.probabilities["h"] == 0.0 and d.probabilities["b"] == 0.0
    # La masse de « b » ne peut aller que vers un label autorisé : elle est retirée.
    assert d.probabilities["a"] == pytest.approx(0.1)
    assert d.transition == "fb"


def test_tau_zero_with_null_probabilities_never_selects_a_forbidden_label():
    """tau = 0 et probabilités toutes nulles : le premier label (interdit) ne sort pas."""
    d = make_gate({"a": 0.0, "b": 0.0, "h": 0.0}, [Constraint("pii", ("a",))], tau=0.0).decide(
        "PII"
    )
    assert d.label != "a" and d.transition != "ta"


@pytest.mark.parametrize(
    "labels", [LABELS, (LabelSpec("a", "ta", tau=0.0), LabelSpec("b", "tb"), LabelSpec("h", "th"))]
)
def test_null_probability_never_routes_automatically(labels):
    """tau = 0 (global ou du label) et probabilités nulles : repli, pas un label arbitraire.

    Variante r01 : avec « simple » interdit, la version corrigée des seules contraintes
    choisissait le premier label autorisé (« complexe », donc le LLM) avec p = 0.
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
    """Un label interdit par deux contraintes : sa masse n'est transférée qu'une fois."""
    constraints = (Constraint("pii", ("a",), "b"), Constraint("f2", ("a",), "h"))
    d = make_gate({"a": 0.6, "b": 0.2, "h": 0.2}, constraints).decide("PII F2")
    assert d.probabilities == pytest.approx({"a": 0.0, "b": 0.8, "h": 0.2})
    assert sum(d.probabilities.values()) <= 1.0 + 1e-9


def test_end_to_end_email_never_reaches_the_llm_even_if_the_loader_is_bypassed():
    """Scénario r01 (variante 3) de bout en bout, configuration injectée sans validation."""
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
    """Garde-fou final : même si la sélection produisait un label interdit, il est refusé."""
    from petri_decide.routing.gate import FORBIDDEN_LABEL, Decision, _enforce_forbidden

    leaked = Decision("p", "ta", "a", 0.9, "confident", {"a": 0.9}, ("pii",), None, "sha256:x")
    guarded = _enforce_forbidden(leaked, frozenset({"a"}), "fb")
    assert (guarded.transition, guarded.label) == ("fb", None)
    assert guarded.reason == f"confident+{FORBIDDEN_LABEL}"
    assert _enforce_forbidden(leaked, frozenset({"b"}), "fb") is leaked


# -- propriété : grille exhaustive ---------------------------------------------------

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
    """Pour toute combinaison (1 ou 2 contraintes, drapeaux, probabilités), aucun label
    interdit par une contrainte active n'est choisi, ni sa transition."""
    _check_never_forbidden(tau)


# -- validation au chargement --------------------------------------------------------


def _template_with(constraints, detectors=("pii",)):
    raw = load_yaml(TEMPLATE)
    raw["routing"]["detectors"] = list(detectors)
    raw["routing"]["constraints"] = constraints
    return raw


@pytest.mark.parametrize(
    ("constraints", "detectors"),
    [
        # Même drapeau, ordre r01 variante 3.
        (
            [
                {"when": "pii", "forbid": ["complexe"], "redirect": "humain"},
                {"when": "pii", "forbid": ["simple"], "redirect": "complexe"},
            ],
            ("pii",),
        ),
        # Même drapeau, ordre r01 variante 1 (redirect vers un label interdit plus haut).
        (
            [
                {"when": "pii", "forbid": ["humain"], "redirect": "simple"},
                {"when": "pii", "forbid": ["complexe"], "redirect": "humain"},
            ],
            ("pii",),
        ),
        # Drapeaux différents : deux détecteurs peuvent se lever sur le même texte.
        (
            [
                {"when": "pii", "forbid": ["complexe"], "redirect": "humain"},
                {"when": "secret", "forbid": ["humain"]},
            ],
            ("pii", "secret"),
        ),
        # Redirect vers un label interdit par la contrainte elle-même.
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
