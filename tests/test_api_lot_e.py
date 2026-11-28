"""0.5.1: API, canonical JSON, typed reasons, Wilson, key rotation (RevueCode m2, m12, S1-S4, S6).

Red on 0.5.0:

* m2: three canonical JSON functions; ``chain.canonical_json`` fell back to ``repr`` and
  none refused ``NaN`` (non-standard JSON);
* m12: ``recommend_tau``, ``fit_temperature``, ``evaluate_gate``, ``load_labeled`` and
  ``ConformalReport`` were not exported at the root, the reasons nowhere, and no leaf
  module had ``__all__``;
* S1: reasons and audit statuses were bare strings; S2: ``Decision`` was built with nine
  positional arguments; S3: French messages and comments in the English code;
* S4: ``recommend_tau`` trusted the observed accuracy of a handful of examples, and
  "nothing routed" was reported as 0 % accuracy;
* S6: ``verify_audit`` accepted a single key and the events did not say which key signed
  them, so a file spanning a key rotation could not be verified.
"""

from __future__ import annotations

import ast
import json
import math
from pathlib import Path

import pytest

import petri_decide
from helpers import TEMPLATE
from petri_decide import MemoryAuditSink, Orchestrator, verify_audit
from petri_decide.audit import chain, hashing
from petri_decide.routing import calibration, conformal, gate

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "petri_decide"
KEY = "test-audit-key-0123456789abcdef"  # test values, not secrets
NEW_KEY = "rotated-audit-key-fedcba9876543210"
SIMPLE = "Résume ce paragraphe."


# -- m2: one canonical JSON -----------------------------------------------------------------


def test_chain_canonical_json_never_falls_back_to_repr():
    with pytest.raises(TypeError, match="cannot be canonicalized"):
        chain.canonical_json({"x": object()})


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf")])
def test_fingerprints_refuse_non_finite_numbers(bad):
    with pytest.raises(ValueError, match="JSON"):
        hashing.stable_hash({"score": bad})
    with pytest.raises(ValueError, match="JSON"):
        chain.canonical_json({"score": bad})


def test_single_canonical_function_keeps_the_historical_formats():
    value = {"b": [1, 2.5, "é"], "a": {"z": None, "y": True}}
    assert hashing.canonical_json(value) == json.dumps(value, sort_keys=True, ensure_ascii=False)
    assert hashing.canonical_json(value, compact=True) == json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    assert chain.canonical_json(value) == hashing.canonical_json(value, compact=True)


def test_conformal_fingerprint_is_unchanged_and_uses_the_shared_function():
    calib = conformal.ConformalCalibration(
        alpha=0.1, mode="global", qhat={"*": 0.42}, labels=("a", "b"), counts={"*": 20}
    )
    import hashlib

    legacy = hashlib.sha256(json.dumps(calib.to_dict(), sort_keys=True).encode()).hexdigest()
    assert legacy in calib.fingerprint
    tree = ast.parse((SRC / "routing" / "conformal.py").read_text(encoding="utf-8"))
    dumps = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "dumps"
        and any(k.arg == "sort_keys" for k in n.keywords)
    ]
    assert dumps == [], "fingerprints go through audit.hashing.canonical_json"


# -- m12: public API ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "recommend_tau",
        "fit_temperature",
        "evaluate_gate",
        "load_labeled",
        "ConformalReport",
        "Reason",
        "RunStatus",
        "wilson_lower_bound",
    ],
)
def test_root_exports(name):
    assert name in petri_decide.__all__
    assert getattr(petri_decide, name) is not None


def _modules():
    return sorted(p for p in SRC.rglob("*.py") if "templates" not in p.parts)


def test_every_module_declares_all():
    missing = []
    for path in _modules():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = {
            t.id
            for node in tree.body
            if isinstance(node, ast.Assign | ast.AnnAssign)
            for t in (node.targets if isinstance(node, ast.Assign) else [node.target])
            if isinstance(t, ast.Name)
        }
        if "__all__" not in names:
            missing.append(str(path.relative_to(SRC)))
    assert missing == []


def test_all_names_exist():
    import importlib

    for path in _modules():
        relative = path.relative_to(SRC).with_suffix("")
        parts = [p for p in relative.parts if p != "__init__"]
        module_name = ".".join(["petri_decide", *parts])
        if module_name.endswith("__main__"):
            continue
        try:
            module = importlib.import_module(module_name)
        except ImportError:  # optional extra not installed (otel...)
            continue
        for name in getattr(module, "__all__", ()):
            assert hasattr(module, name), f"{module_name}.__all__ lists missing {name}"


def test_api_stability_policy_is_documented():
    text = (ROOT / "docs" / "api.md").read_text(encoding="utf-8")
    assert "Stability" in text and "SemVer" in text


# -- S1: typed reasons and statuses -----------------------------------------------------------


def test_reasons_are_a_str_enum_with_the_serialized_values():
    from petri_decide import Reason

    assert Reason("confident") is Reason.CONFIDENT
    assert gate.CONFIDENT is Reason.CONFIDENT and gate.CONFIDENT == "confident"
    assert gate.ROUTER_ERROR is Reason.ROUTER_ERROR
    assert {r.value for r in Reason} >= {
        "below_tau",
        "conformal_singleton",
        "conformal_redirected",
        "not_enabled",
        "router_error",
    }


def test_redirected_decision_lists_its_reasons():
    from petri_decide import Reason

    decision = Orchestrator(TEMPLATE).decide(SIMPLE)
    moved = decision.redirected("elsewhere", gate.NOT_ENABLED)
    assert moved.reason == f"{decision.reason}+not_enabled"  # serialized value unchanged
    assert moved.reasons == (Reason(decision.reason), Reason.NOT_ENABLED)


def test_audit_statuses_are_typed_and_keep_their_values():
    from petri_decide import RunStatus

    assert RunStatus.FINISHED == "terminé" and RunStatus.INCOMPLETE == "incomplet"
    sink = MemoryAuditSink()
    Orchestrator(TEMPLATE, audit=sink, audit_key_env=None).run(SIMPLE, run_id="r")
    report = verify_audit(sink.events, key_env=None)
    assert report.runs["r"] is RunStatus.FINISHED
    assert report.file_mode is chain.FileMode.SHA256 and report.file_mode == "sha256"


# -- S2: Decision by keyword, factories ---------------------------------------------------------


def test_decision_is_keyword_only():
    with pytest.raises(TypeError, match="positional argument"):
        gate.Decision("p", "t", None, None, "confident", {}, (), None, "")  # type: ignore[misc]


def test_decision_factories():
    fallback = gate.Decision.fallback("p", "to_review", gate.ROUTER_ERROR)
    assert (fallback.label, fallback.score, fallback.prediction_set) == (None, None, None)
    assert dict(fallback.probabilities) == {} and fallback.flags == ()
    routed = gate.Decision.route(
        "p", "go", label="a", score=0.9, reason=gate.CONFIDENT, probabilities={"a": 0.9}
    )
    assert routed.label == "a" and routed.reason is gate.Reason.CONFIDENT


# -- S3: one language in the code -----------------------------------------------------------------


@pytest.mark.parametrize(
    "french", ["impossible de charger", "objets Pydantic", "-- boucle", "Contrat d'un stockage"]
)
def test_no_french_message_or_comment_in_the_code(french):
    offenders = [
        str(p.relative_to(SRC)) for p in _modules() if french in p.read_text(encoding="utf-8")
    ]
    assert offenders == []


# -- S4: Wilson lower bound, NaN when nothing is routed ----------------------------------------


def test_wilson_lower_bound():
    assert petri_decide.wilson_lower_bound(0, 0) == 0.0
    assert math.isclose(petri_decide.wilson_lower_bound(9, 10), 0.5958, abs_tol=1e-3)
    assert math.isclose(petri_decide.wilson_lower_bound(190, 200), 0.9102, abs_tol=1e-3)


def test_recommend_tau_requires_the_confidence_bound_to_reach_the_target():
    lucky = calibration.TauRow(tau=0.3, coverage=0.05, accuracy=0.9, fallback_rate=0.95, routed=10)
    solid = calibration.TauRow(
        tau=0.6, coverage=0.04, accuracy=0.95, fallback_rate=0.96, routed=200
    )
    # 0.5.0 picked "lucky" (9/10 observed ≥ 0.85, highest coverage).
    assert calibration.recommend_tau([lucky, solid], 0.85) is solid
    assert calibration.recommend_tau([lucky, solid], 0.85, conservative=False) is lucky


def test_nothing_routed_is_not_zero_accuracy():
    row = calibration.TauRow(tau=0.99, coverage=0.0, accuracy=math.nan, fallback_rate=1.0)
    assert row.routed == 0
    report = conformal.evaluate_conformal(
        conformal.ConformalCalibration(
            alpha=0.1, mode="global", qhat={"*": 0.0}, labels=("a", "b"), counts={"*": 20}
        ),
        [({"a": 0.5, "b": 0.5}, "a")] * 5,
    )
    assert math.isnan(report.singleton_accuracy)


# -- S6: key id in events, several keys at verification ------------------------------------------


def test_events_carry_the_key_id_and_rotation_verifies_with_both_keys():
    sink = MemoryAuditSink()
    Orchestrator(TEMPLATE, audit=sink, audit_key=KEY).run(SIMPLE, run_id="before")
    Orchestrator(TEMPLATE, audit=sink, audit_key=NEW_KEY).run(SIMPLE, run_id="after")
    ids = {e.run_id: e.key_id for e in sink.events}
    assert ids["before"] and ids["after"] and ids["before"] != ids["after"]
    assert KEY not in json.dumps([e.to_dict() for e in sink.events])
    assert not verify_audit(sink.events, key=NEW_KEY, key_env=None).ok
    report = verify_audit(sink.events, keys=[KEY, NEW_KEY], key_env=None)
    assert report.ok, report.errors
    assert set(report.key_ids) == {ids["before"], ids["after"]}


def test_unknown_key_id_is_reported():
    sink = MemoryAuditSink()
    Orchestrator(TEMPLATE, audit=sink, audit_key=KEY).run(SIMPLE)
    report = verify_audit(sink.events, keys=[NEW_KEY], key_env=None)
    assert not report.ok
    assert any("key id" in e for e in report.errors), report.errors
