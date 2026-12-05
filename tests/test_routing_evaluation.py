"""Routing evaluation (0.7.0): measured on the full gate, per case family, without rules.

A routing score is not a probability that the business decision is right: the report
measures what the gate does on a labeled set (automatic share, fallbacks, wrong
automatic routes), and these tests pin those counts.
"""

from __future__ import annotations

import io
import json
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from petri_decide import Orchestrator
from petri_decide.cli import main
from petri_decide.routing.evaluation import EvalCase, evaluate_routing, load_evaluation
from petri_decide.routing.labels import LabelSpec

ROOT = Path(__file__).resolve().parent.parent
CLAIMS = ROOT / "examples" / "claims" / "claims.yaml"
CLAIMS_EVAL = ROOT / "examples" / "claims" / "routing_eval.jsonl"


class TableRouter:
    """Fixed probabilities per text: the evaluation is tested, not a router."""

    thread_safe = True

    def __init__(self, table: Mapping[str, Mapping[str, float]]) -> None:
        self.table = table

    def probabilities(
        self, text: str, labels: Sequence[LabelSpec], instruction: str
    ) -> Mapping[str, float]:
        return self.table[text]


def config() -> dict[str, object]:
    return {
        "name": "eval",
        "net": {
            "places": ["request", "a_done", "b_done", "review", "error_done"],
            "initial": {"request": 1},
            "terminal": ["a_done", "b_done", "review", "error_done"],
            "transitions": {
                "route_a": {"pre": {"request": 1}, "post": {"a_done": 1}},
                "route_b": {"pre": {"request": 1}, "post": {"b_done": 1}},
                "to_review": {"pre": {"request": 1}, "post": {"review": 1}},
                "route_error": {"pre": {"request": 1}, "post": {"error_done": 1}},
            },
        },
        "routing": [
            {
                "name": "p",
                "source": "request",
                "fallback": "to_review",
                "error": "route_error",
                "tau": 0.7,
                "detectors": [],
                "labels": {"a": {"transition": "route_a"}, "b": {"transition": "route_b"}},
            }
        ],
    }


TABLE = {
    "a sure": {"a": 0.9, "b": 0.1},  # expected a, routed a
    "a wrong": {"a": 0.05, "b": 0.95},  # expected a, routed b: wrong automatic route
    "a unsure": {"a": 0.6, "b": 0.4},  # expected a, below tau: fallback
    "b sure": {"a": 0.2, "b": 0.8},  # expected b, routed b
    "human expected": {"a": 0.9, "b": 0.1},  # expected fallback, routed a: wrong
    "human ok": {"a": 0.5, "b": 0.5},  # expected fallback, fallback: right
    "either": {"a": 0.1, "b": 0.9},  # multi-label [a, b], routed b: right
}


def cases() -> list[EvalCase]:
    return [
        EvalCase("a sure", ("a",), ("nominal",)),
        EvalCase("a wrong", ("a",), ("negation",)),
        EvalCase("a unsure", ("a",), ("negation",)),
        EvalCase("b sure", ("b",), ("nominal",)),
        EvalCase("human expected", ("fallback",), ("ambiguity",)),
        EvalCase("human ok", ("fallback",), ("ambiguity",)),
        EvalCase("either", ("a", "b"), ("multi_label",)),
        EvalCase("", ("fallback",), ("malformed",)),
    ]


@pytest.fixture
def gate():  # type: ignore[no-untyped-def]
    orchestrator = Orchestrator(config(), router=TableRouter(TABLE), require_verified=False)
    return orchestrator.gates["p"]


def test_counts_separate_wrong_automatic_routes_from_fallbacks(gate) -> None:  # type: ignore[no-untyped-def]
    report = evaluate_routing(gate, cases())
    assert (report.total, report.routed, report.correct, report.wrong) == (8, 5, 3, 2)
    assert report.fallback == 3  # below tau, ambiguous, malformed (error route)
    assert report.coverage == pytest.approx(5 / 8)
    assert report.fallback_rate == pytest.approx(3 / 8)
    assert report.routed_accuracy == pytest.approx(3 / 5)
    assert report.wrong_rate == pytest.approx(2 / 8)
    assert 0 < report.routed_accuracy_lower < report.routed_accuracy


def test_confusion_matrix_has_fallback_and_error_columns(gate) -> None:  # type: ignore[no-untyped-def]
    report = evaluate_routing(gate, cases())
    assert report.confusion["a"] == {"a": 1, "b": 1, "fallback": 1}
    assert report.confusion["fallback"] == {"a": 1, "fallback": 1, "error": 1}
    assert report.confusion["a|b"] == {"b": 1}


def test_precision_recall_per_label(gate) -> None:  # type: ignore[no-untyped-def]
    report = evaluate_routing(gate, cases())
    a, b = report.per_label["a"], report.per_label["b"]
    # a: predicted twice (a sure, human expected), right once; 3 single-label cases a.
    assert (a.predicted, a.true_positives, a.support) == (2, 1, 3)
    assert a.precision == pytest.approx(0.5) and a.recall == pytest.approx(1 / 3)
    # b: predicted 3 times (a wrong, b sure, either), right twice (multi-label counts).
    assert (b.predicted, b.true_positives, b.support) == (3, 2, 1)
    assert b.precision == pytest.approx(2 / 3) and b.recall == pytest.approx(1.0)


def test_per_tag_breakdown(gate) -> None:  # type: ignore[no-untyped-def]
    tags = evaluate_routing(gate, cases()).per_tag
    assert (tags["negation"].total, tags["negation"].wrong, tags["negation"].fallback) == (2, 1, 1)
    assert (tags["multi_label"].correct, tags["nominal"].correct) == (1, 2)


def test_report_is_json_and_says_a_score_is_not_a_probability(gate) -> None:  # type: ignore[no-untyped-def]
    data = evaluate_routing(gate, cases()).to_dict()
    json.dumps(data)
    assert data["coverage"] == pytest.approx(5 / 8)
    assert "not a probability" in data["note"]
    assert "text" not in json.dumps(data["confusion"])  # counts only, no request text


def test_unknown_label_is_refused(gate) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ValueError, match="unknown label"):
        evaluate_routing(gate, [EvalCase("a sure", ("zzz",), ())])


def test_load_evaluation_accepts_lists_and_tags(tmp_path: Path) -> None:
    path = tmp_path / "eval.jsonl"
    path.write_text(
        '{"text": "x", "label": "a"}\n\n{"text": "y", "label": ["a", "b"], "tags": ["t"]}\n',
        encoding="utf-8",
    )
    assert load_evaluation(path) == [EvalCase("x", ("a",), ()), EvalCase("y", ("a", "b"), ("t",))]
    path.write_text('{"text": "x"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match=":1:"):
        load_evaluation(path)
    path.write_text('{"text": "x", "label": []}\n', encoding="utf-8")
    with pytest.raises(ValueError, match=":1:"):
        load_evaluation(path)


def test_claims_evaluation_set_covers_the_hard_families() -> None:
    families: dict[str, int] = {}
    for case in load_evaluation(CLAIMS_EVAL):
        for tag in case.tags:
            families[tag] = families.get(tag, 0) + 1
    for family in ("negation", "paraphrase", "ambiguity", "typo", "multi_label", "out_of_scope"):
        assert families.get(family, 0) >= 5, family
    assert any(len(case.labels) > 1 for case in load_evaluation(CLAIMS_EVAL))


def run_cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_cli_evaluate_prints_the_report() -> None:
    code, out, _ = run_cli("evaluate", str(CLAIMS), str(CLAIMS_EVAL))
    assert code == 0
    for part in ("coverage", "fallback", "wrong automatic", "negation", "confusion"):
        assert part in out.lower(), part
    assert "not a probability" in out


def test_cli_evaluate_json_and_router_comparison() -> None:
    code, out, _ = run_cli(
        "evaluate",
        str(CLAIMS),
        str(CLAIMS_EVAL),
        "--router",
        "keyword",
        "--router",
        "gliner",
        "--json",
    )
    assert code == 0
    data = json.loads(out)
    assert [row["router"] for row in data["routers"]] == ["keyword", "gliner"]
    keyword = data["routers"][0]
    assert keyword["report"]["total"] == len(load_evaluation(CLAIMS_EVAL))
    gliner = data["routers"][1]
    assert ("report" in gliner) != ("unavailable" in gliner)  # measured, or said why not
