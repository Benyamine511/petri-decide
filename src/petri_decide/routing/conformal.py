"""Conformal prediction for routing (*split conformal prediction*).

Instead of a hand-picked ``tau`` threshold, a threshold is calibrated on labeled
examples that offers a **statistical guarantee**: the right route belongs to the
predicted set with a probability of at least ``1 - alpha``, whatever the router, as long
as production data resembles calibration data (exchangeability).

Decision rule in the gate (after removing the labels forbidden by the active
constraints):

* predicted set = a single, **properly calibrated** label → automatic route;
* empty set, several labels, or a set containing an **undercalibrated** label (see
  :attr:`ConformalCalibration.undercalibrated`) → ``fallback``.

Two modes:

* ``global``: a single threshold, coverage guaranteed **on average**;
* ``mondrian``: one threshold per true label, guarantee **per label** (preferred for
  critical routes, but it needs enough examples of each label).
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

Mode = Literal["global", "mondrian"]
_EPS = 1e-12
GLOBAL_KEY = "*"


def _check_alpha(alpha: float) -> None:
    if not 0.0 < alpha < 1.0:
        raise ValueError("alpha must be in ]0, 1[")


def minimum_calibration_size(alpha: float) -> int:
    """Smallest number of examples ``n`` such that ``⌈(n + 1)(1 - alpha)⌉ ≤ n``.

    Below it, the conformal quantile is ``1.0``: the threshold is zero and the label has
    no guarantee (19 examples for alpha = 0.05; 9 for 0.1; 4 for 0.2).
    """
    _check_alpha(alpha)
    # Rounding: prevents a floating-point error from shifting the result.
    return math.ceil(round((1.0 - alpha) / alpha, 9))


def conformal_quantile(scores: Sequence[float], alpha: float) -> float:
    """Conformal quantile of the nonconformity scores.

    Rank ``k = ⌈(n + 1)(1 - alpha)⌉``; if ``k > n`` there are not enough examples to
    guarantee the coverage and the quantile is ``1.0`` (all labels are then included,
    which sends to the fallback: safe behavior by default).
    """
    _check_alpha(alpha)
    n = len(scores)
    if n == 0:
        return 1.0
    # Rounding: prevents a floating-point error (9.000000000000002) from shifting the rank.
    k = math.ceil(round((n + 1) * (1.0 - alpha), 9))
    if k > n:
        return 1.0
    return sorted(scores)[k - 1]


@dataclass(frozen=True)
class ConformalCalibration:
    """Conformal thresholds of a decision point (JSON-serializable)."""

    alpha: float
    mode: Mode
    labels: tuple[str, ...]
    qhat: Mapping[str, float]
    counts: Mapping[str, int]
    point: str = ""
    warnings: tuple[str, ...] = field(default=())

    def __post_init__(self) -> None:
        _check_alpha(self.alpha)

    def threshold(self, label: str) -> float:
        """Minimal probability for a label to enter the predicted set."""
        q = self.qhat[label] if self.mode == "mondrian" else self.qhat[GLOBAL_KEY]
        return 1.0 - q

    def prediction_set(self, probabilities: Mapping[str, float]) -> tuple[str, ...]:
        """Kept labels: those whose probability reaches their threshold."""
        return tuple(
            label
            for label in self.labels
            if probabilities.get(label, 0.0) >= self.threshold(label) - _EPS
        )

    @property
    def undercalibrated(self) -> frozenset[str]:
        """Labels **without guarantee**: any predicted set containing one goes to fallback.

        A label is undercalibrated if its threshold is zero (it is then always in the
        predicted set) or if ``counts`` shows fewer than :func:`minimum_calibration_size`
        examples. A label absent from ``counts`` counts as 0 examples; if ``counts`` is
        entirely absent (hand-written file), only the zero-threshold criterion applies. In
        ``global`` mode, the criterion applies to the common threshold and the total
        number of examples, hence to all labels at once.
        """
        minimum = minimum_calibration_size(self.alpha)
        if self.mode == "global":
            too_few = bool(self.counts) and sum(self.counts.values()) < minimum
            if too_few or self.threshold(GLOBAL_KEY) <= _EPS:
                return frozenset(self.labels)
            return frozenset()
        return frozenset(
            label
            for label in self.labels
            if self.threshold(label) <= _EPS
            or (bool(self.counts) and self.counts.get(label, 0) < minimum)
        )

    def to_dict(self) -> dict[str, Any]:
        """Stable JSON representation."""
        return {
            "format": "petri-decide/conformal@1",
            "alpha": self.alpha,
            "mode": self.mode,
            "point": self.point,
            "labels": list(self.labels),
            "qhat": dict(self.qhat),
            "counts": dict(self.counts),
            "warnings": list(self.warnings),
        }

    @property
    def fingerprint(self) -> str:
        """SHA-256 fingerprint of the calibration (traced in the provenance)."""
        payload = json.dumps(self.to_dict(), sort_keys=True).encode()
        return "sha256:" + hashlib.sha256(payload).hexdigest()

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ConformalCalibration:
        """Read a calibration back; raises ``ValueError`` if the content is inconsistent."""
        if data.get("format") != "petri-decide/conformal@1":
            raise ValueError("unknown calibration format")
        mode = data["mode"]
        if mode not in ("global", "mondrian"):
            raise ValueError(f"unknown mode: {mode!r}")
        labels = tuple(str(x) for x in data["labels"])
        qhat = {str(k): float(v) for k, v in data["qhat"].items()}
        needed = set(labels) if mode == "mondrian" else {GLOBAL_KEY}
        if not needed <= set(qhat):
            raise ValueError("qhat incomplete for the declared labels")
        return cls(
            alpha=float(data["alpha"]),
            mode=mode,
            labels=labels,
            qhat=qhat,
            counts={str(k): int(v) for k, v in data.get("counts", {}).items()},
            point=str(data.get("point", "")),
            warnings=tuple(str(w) for w in data.get("warnings", ())),
        )

    def save(self, path: str | Path) -> None:
        """Write the calibration as JSON."""
        Path(path).write_text(
            json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
            newline="\n",
        )

    @classmethod
    def load(cls, path: str | Path) -> ConformalCalibration:
        """Read a calibration written by :meth:`save`."""
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def fit_conformal(
    samples: Iterable[tuple[Mapping[str, float], str]],
    labels: Sequence[str],
    *,
    alpha: float = 0.1,
    mode: Mode = "mondrian",
    point: str = "",
) -> ConformalCalibration:
    """Calibrate the thresholds from ``(probabilities, true label)`` pairs.

    The nonconformity score of an example is ``1 - p(true label)``. Use examples **never
    seen** while tuning the label descriptions.

    Args:
        samples: ``(probabilities per label, true label)`` pairs.
        labels: labels of the point (in ``mondrian`` mode, a label with too few examples
            is undercalibrated).
        alpha: target error rate; guaranteed coverage ``1 - alpha``.
        mode: ``"mondrian"`` (one threshold per label) or ``"global"`` (a single one).
        point: name of the point, recorded in the calibration.
    """
    labels = tuple(labels)
    by_label: dict[str, list[float]] = {label: [] for label in labels}
    all_scores: list[float] = []
    for probabilities, truth in samples:
        if truth not in by_label:
            raise ValueError(f"unknown true label: {truth!r}")
        score = 1.0 - float(probabilities.get(truth, 0.0))
        by_label[truth].append(score)
        all_scores.append(score)
    if not all_scores:
        raise ValueError("no calibration example")

    counts = {label: len(scores) for label, scores in by_label.items()}
    warnings: list[str] = []
    minimum = minimum_calibration_size(alpha)
    if mode == "global":
        qhat = {GLOBAL_KEY: conformal_quantile(all_scores, alpha)}
        if len(all_scores) < minimum:
            warnings.append(
                f"{len(all_scores)} examples < {minimum}: maximal threshold, everything "
                "will go to the fallback"
            )
    else:
        qhat = {label: conformal_quantile(by_label[label], alpha) for label in labels}
        warnings.extend(
            f"label {label!r}: {counts[label]} example(s) < {minimum}, it will always be "
            "included and any set containing it will go to the fallback"
            for label in labels
            if counts[label] < minimum
        )
    return ConformalCalibration(
        alpha=alpha,
        mode=mode,
        labels=labels,
        qhat=qhat,
        counts=counts,
        point=point,
        warnings=tuple(warnings),
    )


@dataclass(frozen=True)
class ConformalReport:
    """Measurements of a calibration on a separate evaluation set."""

    n: int
    coverage: float
    """Share of examples whose true label is in the predicted set (target ≥ 1 - α)."""
    singleton_rate: float
    """Share routed automatically (single-label set, properly calibrated)."""
    singleton_accuracy: float
    """Accuracy on the share routed automatically."""
    mean_set_size: float


def evaluate_conformal(
    calibration: ConformalCalibration, samples: Iterable[tuple[Mapping[str, float], str]]
) -> ConformalReport:
    """Evaluate a calibration; to do on examples **not** used to calibrate it.

    Args:
        calibration: calibration to evaluate.
        samples: ``(probabilities per label, true label)`` pairs.
    """
    n = covered = singletons = correct = total_size = 0
    undercalibrated = calibration.undercalibrated
    for probabilities, truth in samples:
        predicted = calibration.prediction_set(probabilities)
        n += 1
        covered += truth in predicted
        total_size += len(predicted)
        # Same rule as the gate: an undercalibrated singleton goes to the fallback.
        if len(predicted) == 1 and predicted[0] not in undercalibrated:
            singletons += 1
            correct += predicted[0] == truth
    if n == 0:
        raise ValueError("no evaluation example")
    return ConformalReport(
        n=n,
        coverage=covered / n,
        singleton_rate=singletons / n,
        singleton_accuracy=correct / singletons if singletons else 0.0,
        mean_set_size=total_size / n,
    )
