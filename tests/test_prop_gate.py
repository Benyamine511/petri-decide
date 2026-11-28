"""Property-based tests (hypothesis) for routing/gate.py, proposed by the 0.5.0 review."""

from __future__ import annotations

import json
import math

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from petri_decide import ContractViolation, MalformedInput
from petri_decide.audit.hashing import sha256_text
from petri_decide.routing import Constraint, DecisionGate, DecisionPoint, LabelSpec
from petri_decide.routing.adjust import adjust_probabilities
from petri_decide.routing.conformal import fit_conformal
from petri_decide.routing.gate import (
    ALL_FORBIDDEN,
    BELOW_TAU,
    CONFIDENT,
    CONFORMAL_SINGLETON,
    FORBIDDEN_LABEL,
    MALFORMED,
)

SETTINGS = settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
NAMES = ("a", "b", "h")
LABELS = tuple(LabelSpec(n, f"t{n}") for n in NAMES)
DETECTORS = {"pii": lambda t: "PII" in t, "f2": lambda t: "F2" in t}
TEXTS = {(): "rien", ("pii",): "PII", ("f2",): "F2", ("pii", "f2"): "PII F2"}


class Router:
    def __init__(self, probabilities):
        self.p = probabilities

    def probabilities(self, text, labels, instruction):
        return self.p


@st.composite
def probas(draw):
    raw = [draw(st.floats(0.0, 1.0)) for _ in NAMES]
    total = sum(raw)
    if total > 1.0:
        raw = [min(1.0, x / total) for x in raw]
        # floating-point normalization can exceed 1 by a few ulp: stay under the tolerance
    return dict(zip(NAMES, raw, strict=False))


constraints_st = st.lists(
    st.builds(
        Constraint,
        when=st.sampled_from(["pii", "f2"]),
        forbid=st.lists(st.sampled_from(NAMES), min_size=1, max_size=3, unique=True).map(tuple),
        redirect=st.one_of(st.none(), st.sampled_from(NAMES)),
    ),
    max_size=4,
)
flags_st = st.sampled_from(list(TEXTS))


def make_gate(p, constraints=(), tau=0.6, conformal=None, labels=LABELS, **kw):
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
        **kw,
    )
    return DecisionGate(point, Router(p), DETECTORS)


def _cal(alpha=0.1, mode="mondrian"):
    rows = []
    for n in NAMES:
        for k in range(30):
            p = dict.fromkeys(NAMES, 0.0)
            p[n] = 0.5 + k / 60
            rest = (1 - p[n]) / 2
            for m in NAMES:
                if m != n:
                    p[m] = rest
            rows.append((p, n))
    return fit_conformal(rows, NAMES, alpha=alpha, mode=mode)


CALS = [None, _cal(), _cal(mode="global"), _cal(alpha=0.3)]


# -- decision invariants -------------------------------------------------------------------


@SETTINGS
@given(probas(), constraints_st, flags_st, st.floats(0.0, 1.0), st.sampled_from(range(len(CALS))))
def test_decision_invariants(p, constraints, flags, tau, cal_index):
    gate = make_gate(p, constraints, tau=tau, conformal=CALS[cal_index])
    d = gate.decide(TEXTS[flags])
    forbidden = {lab for c in constraints if c.when in flags for lab in c.forbid}
    # 1. never a forbidden label
    assert d.label not in forbidden
    # 2. transition consistent with the label
    if d.label is None:
        assert d.transition == "fb"
    else:
        assert d.transition == f"t{d.label}"
        assert d.score == d.probabilities[d.label] > 0.0
    # 3. probabilities: forbidden at zero, sum not increased
    assert all(d.probabilities[f] == 0.0 for f in forbidden)
    assert sum(d.probabilities.values()) <= sum(p.values()) + 1e-9
    # 4. tau mode: route => threshold reached; conformal mode: route => singleton
    if d.label is not None:
        if CALS[cal_index] is None:
            assert d.reason == CONFIDENT and d.probabilities[d.label] >= tau
        else:
            # 0.5.1: conformal_redirected = deterministic redirection, empty set
            assert (d.reason, d.prediction_set) in {
                (CONFORMAL_SINGLETON, (d.label,)),
                ("conformal_redirected", ()),
            }
    if forbidden >= set(NAMES):
        assert d.reason == ALL_FORBIDDEN
    # 5. serializable
    json.dumps(d.to_dict())
    # 6. deterministic / idempotent
    assert gate.decide(TEXTS[flags]) == d
    assert d.content_hash == sha256_text(TEXTS[flags])


@SETTINGS
@given(probas(), constraints_st, flags_st, st.data())
def test_forbidden_set_and_route_do_not_depend_on_constraint_order(p, constraints, flags, data):
    perm = data.draw(st.permutations(constraints))
    d1 = make_gate(p, constraints).decide(TEXTS[flags])
    d2 = make_gate(p, perm).decide(TEXTS[flags])
    forbidden = {lab for c in constraints if c.when in flags for lab in c.forbid}
    assert d1.label not in forbidden and d2.label not in forbidden
    # without redirection, the order changes nothing at all
    if all(c.redirect is None for c in constraints):
        assert d1 == d2


@SETTINGS
@given(probas(), st.floats(0.0, 1.0))
def test_tau_mode_is_monotone_in_the_top_probability(p, tau):
    d = make_gate(p, tau=tau).decide("rien")
    if d.reason == CONFIDENT:
        boosted = dict(p)
        rest = sum(v for k, v in p.items() if k != d.label)
        boosted[d.label] = max(p[d.label], 1.0 - rest)
        assert make_gate(boosted, tau=tau).decide("rien").label == d.label
    if d.reason == BELOW_TAU:
        assert make_gate(p, tau=min(1.0, tau + 0.1)).decide("rien").reason == BELOW_TAU


# -- router contract ----------------------------------------------------------------------


@SETTINGS
@given(
    st.sampled_from(NAMES),
    st.one_of(
        st.just(math.nan),
        st.just(math.inf),
        st.just(-math.inf),
        st.floats(max_value=-1e-12, allow_nan=False, allow_infinity=False),
        st.floats(min_value=1.0 + 1e-9, allow_nan=False, allow_infinity=False),
        st.booleans(),
        st.text(max_size=3),
        st.none(),
        st.complex_numbers(),
    ),
)
def test_any_invalid_probability_is_a_contract_violation(name, bad):
    p = dict.fromkeys(NAMES, 0.0)
    p[name] = bad
    with pytest.raises(ContractViolation, match="invalid probability for"):
        make_gate(p).decide("rien")


@pytest.mark.parametrize("extra", [5e-7, 9e-7])
def test_sum_tolerance_boundary_is_accepted(extra):
    make_gate({"a": 0.5, "b": 0.5 + extra, "h": 0.0}).decide("rien")


def test_sum_just_above_tolerance_is_refused():
    with pytest.raises(ContractViolation, match="sum"):
        make_gate({"a": 0.5, "b": 0.5 + 2e-6, "h": 0.0}).decide("rien")


def test_non_mapping_router_output_is_refused():
    with pytest.raises(ContractViolation, match="mapping"):
        make_gate([("a", 1.0)]).decide("rien")


def test_numpy_scalars():
    np = pytest.importorskip("numpy")
    # np.float64 is a float subclass: accepted
    make_gate({"a": np.float64(0.9), "b": 0.0, "h": 0.0}).decide("rien")
    # np.float32 is not: refused (documented; convert with float())
    with pytest.raises(ContractViolation, match="invalid probability for 'a'"):
        make_gate({"a": np.float32(0.9), "b": 0.0, "h": 0.0}).decide("rien")


# -- input validation ---------------------------------------------------------------------


@SETTINGS
@given(st.one_of(st.integers(), st.binary(), st.none(), st.lists(st.text()), st.floats()))
def test_non_text_inputs_go_to_error(value):
    d = make_gate({"a": 1.0, "b": 0.0, "h": 0.0}).decide(value)
    assert (d.transition, d.reason, d.label) == ("err", MALFORMED, None)
    with pytest.raises(MalformedInput, match="non-text input"):
        DecisionGate(
            DecisionPoint(
                name="p", source="s", labels=LABELS, fallback="fb", error=None, detectors=()
            ),
            Router({"a": 1.0, "b": 0.0, "h": 0.0}),
            {},
        ).decide(value)


@SETTINGS
@given(st.text(alphabet=" \t\n\r\x0b\x0c\u00a0\u2003", max_size=20))
def test_whitespace_only_is_malformed(text):
    assert make_gate({"a": 1.0, "b": 0.0, "h": 0.0}).decide(text).reason == MALFORMED


@SETTINGS
@given(
    st.text(min_size=1, max_size=20).filter(str.strip),
    st.sampled_from([chr(c) for c in [*range(9), 11, 12, *range(14, 32), 127]]),
)
def test_control_characters_are_malformed(text, ctrl):
    assert make_gate({"a": 1.0, "b": 0.0, "h": 0.0}).decide(text + ctrl).reason == MALFORMED


@pytest.mark.parametrize(("size", "reason"), [(10, CONFIDENT), (11, MALFORMED)])
def test_max_chars_boundary(size, reason):
    assert (
        make_gate({"a": 1.0, "b": 0.0, "h": 0.0}, max_chars=10).decide("x" * size).reason == reason
    )


# -- adjust (bias / temperature) ---------------------------------------------------------


@SETTINGS
@given(probas(), st.floats(0.01, 100.0), st.lists(st.floats(-20, 20), min_size=3, max_size=3))
def test_adjust_keeps_mass_zeros_and_bounds(p, temperature, bias):
    out = adjust_probabilities(
        p, temperature=temperature, bias=dict(zip(NAMES, bias, strict=False))
    )
    assert set(out) == set(p)
    assert all(0.0 <= v <= 1.0 for v in out.values())
    assert all(out[k] == 0.0 for k, v in p.items() if v == 0.0)
    assert math.isclose(sum(out.values()), sum(p.values()), rel_tol=1e-9, abs_tol=1e-12)


@SETTINGS
@given(probas(), st.floats(0.01, 100.0))
def test_temperature_alone_preserves_the_ranking(p, temperature):
    out = adjust_probabilities(p, temperature=temperature)
    for x in NAMES:
        for y in NAMES:
            if p[x] > p[y] and p[y] > 0:
                assert out[x] >= out[y]


@SETTINGS
@given(probas())
def test_identity_without_adjustment(p):
    assert adjust_probabilities(p) == p
    assert adjust_probabilities(p, temperature=1.0, bias={}) == p


@SETTINGS
@given(probas(), st.floats(min_value=5e-324, max_value=1e-300))
def test_extreme_temperatures_never_produce_nan(p, temperature):
    out = adjust_probabilities(p, temperature=temperature)
    assert all(math.isfinite(v) for v in out.values())
    assert sum(out.values()) <= 1.0 + 1e-9


@pytest.mark.parametrize(
    ("router", "kw"),
    [
        ({"a": 0.0, "b": 0.0, "h": 0.5}, {"temperature": 5e-324}),
        (
            {"a": 0.01, "b": 0.0, "h": 0.5},
            {"temperature": 0.5, "bias": {"a": -1e308, "b": 0.0, "h": 0.0}},
        ),
    ],
)
def test_gate_never_routes_after_a_non_finite_adjustment(router, kw):
    d = make_gate(router, tau=0.75, **kw).decide("bonjour")
    assert sum(d.probabilities.values()) <= 1.0 + 1e-6
    assert d.label != "a"


# -- final guard -------------------------------------------------------------------------


def test_final_guard_redirects_a_forbidden_label(monkeypatch):
    from petri_decide.routing import gate as gate_module

    g = make_gate({"a": 0.9, "b": 0.0, "h": 0.0}, [Constraint("pii", ("a",))], tau=0.0)
    real_select = g._select

    def leaky(probabilities, flags, forbidden, content_hash, *rest):
        d = real_select(probabilities, flags, frozenset(), content_hash, *rest)
        return gate_module.Decision.route(
            d.point,
            "ta",
            label="a",
            score=0.9,
            reason=CONFIDENT,
            probabilities=d.probabilities,
            flags=d.flags,
            content_hash=d.content_hash,
        )

    monkeypatch.setattr(g, "_select", leaky)
    d = g.decide("PII")
    assert (d.transition, d.label, d.reason) == ("fb", None, f"{CONFIDENT}+{FORBIDDEN_LABEL}")
