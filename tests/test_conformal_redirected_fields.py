"""0.6.0, round 3c (Tests, mutation): every field of a ``conformal_redirected`` decision.

The redirected branch of ``DecisionGate._select`` was only reached at random by the
property test ``test_prop_gate::test_decision_invariants``; three mutants (score, flags
and content hash set to ``None``) survived depending on the draw. This test reaches the
branch deterministically and fixes every field of the decision.
"""

from __future__ import annotations

import pytest

from petri_decide.routing import Constraint, DecisionGate
from test_decision_validation import Fixed, _cal, _point


def _redirected(content_hash=None):
    point = _point(
        constraints=(Constraint("pii", ("cloud",), redirect="local"),), conformal=_cal(qhat=0.5)
    )
    gate = DecisionGate(
        point, Fixed({"cloud": 0.60, "local": 0.35, "humain": 0.05}), {"pii": lambda t: True}
    )
    return gate.decide("texte", content_hash=content_hash)


def test_every_field_of_a_redirected_decision():
    decision = _redirected(content_hash="sha256:abc")
    assert decision.reason == "conformal_redirected"
    assert (decision.point, decision.label, decision.transition) == ("p", "local", "t_local")
    assert decision.prediction_set == ()
    assert decision.flags == ("pii",)
    assert decision.content_hash == "sha256:abc"
    assert decision.score == decision.probabilities["local"]
    assert decision.score == pytest.approx(0.95)
    assert decision.probabilities["cloud"] == 0.0


def test_the_default_content_hash_of_a_redirected_decision_is_kept():
    decision = _redirected()
    assert isinstance(decision.content_hash, str)
    assert decision.content_hash == _redirected().content_hash
