"""Routing evaluation (0.7.0): what the full gate does on a labeled set.

Unlike the calibration (router alone), the evaluation goes through :meth:`DecisionGate.
decide`: ``tau``, detectors, constraints and conformal sets included, as in production.
Each case ends in one of three ways:

* **routed right**: the gate chose one of the expected labels;
* **routed wrong**: the gate chose a label that was not expected, or routed a case
  whose expected answer is ``fallback`` (a human). This is the error that costs: it is
  executed without anyone looking;
* **not routed**: the fallback (a human) or the error transition (malformed input).
  It costs a review, not a wrong decision.

A routing score is not a probability that the business decision is right: it only
ranks the labels for this router. The report measures, on the cases given, how often
the gate routes automatically and how often it is wrong when it does; it says nothing
of cases unlike them. Keep the fallback to a human for what the set does not cover.

The set is JSON Lines: ``{"text", "label", "tags"}``, where ``label`` is a label, a list
of acceptable labels (a request with several causes) or ``"fallback"`` (a human must
decide), and ``tags`` (optional) names the case families (``negation``, ``typo``...)
reported separately.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .calibration import wilson_lower_bound
from .gate import DecisionGate
from .point import FALLBACK

__all__ = [
    "ERROR",
    "NOTE",
    "EvalCase",
    "LabelScore",
    "RoutingEvaluation",
    "TagScore",
    "evaluate_routing",
    "load_evaluation",
    "render",
]

ERROR = "error"
"""Predicted class of a case sent to the error transition (malformed input)."""

NOTE = (
    "A routing score is not a probability that the business decision is right; these "
    "rates hold for cases like those evaluated only. Keep the fallback to a human."
)


@dataclass(frozen=True)
class EvalCase:
    """A case of the evaluation set: the text, the acceptable labels, its families."""

    text: str
    labels: tuple[str, ...]
    tags: tuple[str, ...] = ()


def load_evaluation(path: str | Path) -> list[EvalCase]:
    """Read a JSON Lines evaluation set (see the module docstring).

    Raises ``ValueError`` (with the line number) if a line is invalid.
    """
    cases: list[EvalCase] = []
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            label = row["label"]
            labels = (label,) if isinstance(label, str) else tuple(label)
            tags = tuple(row.get("tags", ()))
            if not labels or not all(isinstance(x, str) for x in (*labels, *tags)):
                raise TypeError("label")
            cases.append(EvalCase(str(row["text"]), labels, tags))
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ValueError(f"{path}:{number}: invalid line ({type(exc).__name__})") from None
    return cases


@dataclass(frozen=True)
class LabelScore:
    """Precision and recall of one label.

    ``predicted``: cases routed to the label; ``true_positives``: those among them where
    the label was acceptable; ``support``: cases whose **only** expected label it is (the
    recall counts them, a multi-label case counts in the precision only).
    """

    predicted: int = 0
    true_positives: int = 0
    support: int = 0
    found: int = 0

    @property
    def precision(self) -> float | None:
        """Share of the routes to the label that were right (``None`` without route)."""
        return self.true_positives / self.predicted if self.predicted else None

    @property
    def recall(self) -> float | None:
        """Share of the label's own cases routed to it (``None`` without such case)."""
        return self.found / self.support if self.support else None


@dataclass
class TagScore:
    """Counts of one case family."""

    total: int = 0
    correct: int = 0
    wrong: int = 0
    fallback: int = 0


@dataclass(frozen=True)
class RoutingEvaluation:
    """Report of :func:`evaluate_routing`. Counts only: no request text."""

    point: str
    total: int
    correct: int
    wrong: int
    fallback: int
    confusion: Mapping[str, Mapping[str, int]]
    per_label: Mapping[str, LabelScore]
    per_tag: Mapping[str, TagScore] = field(default_factory=dict)

    @property
    def routed(self) -> int:
        """Cases routed automatically, right or wrong."""
        return self.correct + self.wrong

    @property
    def coverage(self) -> float:
        """Share of cases routed automatically."""
        return self.routed / self.total if self.total else 0.0

    @property
    def fallback_rate(self) -> float:
        """Share of cases left to a human or the error transition."""
        return self.fallback / self.total if self.total else 0.0

    @property
    def routed_accuracy(self) -> float | None:
        """Share of automatic routes that were right."""
        return self.correct / self.routed if self.routed else None

    @property
    def routed_accuracy_lower(self) -> float:
        """95 % Wilson lower bound of :attr:`routed_accuracy` (0 without route)."""
        return wilson_lower_bound(self.correct, self.routed)

    @property
    def wrong_rate(self) -> float:
        """Share of all cases routed automatically to a wrong label."""
        return self.wrong / self.total if self.total else 0.0

    def to_dict(self) -> dict[str, Any]:
        """JSON representation (counts and rates)."""
        return {
            "point": self.point,
            "total": self.total,
            "routed": self.routed,
            "correct": self.correct,
            "wrong": self.wrong,
            "fallback": self.fallback,
            "coverage": self.coverage,
            "fallback_rate": self.fallback_rate,
            "routed_accuracy": self.routed_accuracy,
            "routed_accuracy_lower": self.routed_accuracy_lower,
            "wrong_rate": self.wrong_rate,
            "per_label": {
                name: {
                    "predicted": s.predicted,
                    "precision": s.precision,
                    "support": s.support,
                    "recall": s.recall,
                }
                for name, s in self.per_label.items()
            },
            "per_tag": {name: vars(s).copy() for name, s in self.per_tag.items()},
            "confusion": {row: dict(cols) for row, cols in self.confusion.items()},
            "note": NOTE,
        }


def _predicted(gate: DecisionGate, text: str) -> str:
    """Label the gate routes ``text`` to, or ``fallback`` / ``error``."""
    point = gate.point
    decision = gate.decide(text)
    if decision.label is not None and decision.transition == point.label(decision.label).transition:
        return decision.label
    return ERROR if decision.transition == point.error else FALLBACK


def evaluate_routing(gate: DecisionGate, cases: Iterable[EvalCase]) -> RoutingEvaluation:
    """Run the full gate on each case and count (see the module docstring).

    Args:
        gate: gate of the point to evaluate (``orchestrator.gates[name]``).
        cases: labeled cases (:func:`load_evaluation`); an unknown label raises
            ``ValueError``.
    """
    names = set(gate.point.label_names)
    known = names | {FALLBACK}
    confusion: dict[str, dict[str, int]] = {}
    scores = {name: [0, 0, 0, 0] for name in gate.point.label_names}  # pred, tp, sup, found
    tags: dict[str, TagScore] = {}
    total = correct = wrong = fallback = 0
    for case in cases:
        unknown = [label for label in case.labels if label not in known]
        if unknown:
            raise ValueError(f"unknown label for point {gate.point.name!r}: {unknown[0]!r}")
        predicted = _predicted(gate, case.text)
        routed = predicted in names
        right = predicted in case.labels
        total += 1
        if not routed:
            fallback += 1
            outcome = "fallback"
        elif right:
            correct += 1
            outcome = "correct"
        else:
            wrong += 1
            outcome = "wrong"
        row = confusion.setdefault("|".join(sorted(case.labels)), {})
        row[predicted] = row.get(predicted, 0) + 1
        if routed:
            scores[predicted][0] += 1
            scores[predicted][1] += right
        if len(case.labels) == 1 and case.labels[0] in names:
            scores[case.labels[0]][2] += 1
            scores[case.labels[0]][3] += right
        for tag in case.tags:
            score = tags.setdefault(tag, TagScore())
            score.total += 1
            setattr(score, outcome, getattr(score, outcome) + 1)
    return RoutingEvaluation(
        point=gate.point.name,
        total=total,
        correct=correct,
        wrong=wrong,
        fallback=fallback,
        confusion=confusion,
        per_label={name: LabelScore(*counts) for name, counts in scores.items()},
        per_tag=tags,
    )


def _rate(value: float | None) -> str:
    return "  -  " if value is None else f"{value:6.1%}"


def render(report: RoutingEvaluation) -> str:
    """Text report: rates, per label, per family, confusion matrix."""
    lines = [
        f"Point {report.point!r}: {report.total} case(s)",
        f"  coverage (routed automatically) {_rate(report.coverage)}"
        f"   fallback (human or error) {_rate(report.fallback_rate)}",
        f"  accuracy of the automatic routes {_rate(report.routed_accuracy)}"
        f" (95% lower bound {report.routed_accuracy_lower:.1%})",
        f"  wrong automatic routes {report.wrong}/{report.total} ({_rate(report.wrong_rate)})",
        "  label                 precision   recall  routed  support",
    ]
    for name, score in report.per_label.items():
        lines.append(
            f"  {name:20s} {_rate(score.precision)}  {_rate(score.recall)}"
            f"  {score.predicted:6d}  {score.support:7d}"
        )
    if report.per_tag:
        lines.append("  family                 cases  right  wrong  fallback")
        for name, tag in sorted(report.per_tag.items()):
            lines.append(
                f"  {name:20s} {tag.total:6d} {tag.correct:6d} {tag.wrong:6d} {tag.fallback:9d}"
            )
    columns = [*report.per_label, FALLBACK, ERROR]
    lines.append("  confusion (expected \\ predicted): " + " ".join(f"{c:>9s}" for c in columns))
    for row, counts in report.confusion.items():
        cells = " ".join(f"{counts.get(c, 0):9d}" for c in columns)
        lines.append(f"  {row:34s} {cells}")
    lines.append(NOTE)
    return "\n".join(lines)
