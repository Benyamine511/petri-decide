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
import warnings as _warnings
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

from ..audit.hashing import canonical_json
from ..persistence.formats import check_format

__all__ = [
    "FORMAT",
    "FORMAT_V1",
    "GLOBAL_KEY",
    "MODES",
    "ConformalCalibration",
    "ConformalReport",
    "Mode",
    "conformal_quantile",
    "evaluate_conformal",
    "fit_conformal",
    "minimum_calibration_size",
]

Mode = Literal["global", "mondrian"]
MODES: tuple[Mode, ...] = ("global", "mondrian")
_EPS = 1e-12
GLOBAL_KEY = "*"
FORMAT_V1 = "petri-decide/conformal@1"
FORMAT = "petri-decide/conformal@2"
"""Current file format (0.6.0): adds ``context``, the fingerprint of the routing context."""


def _check_alpha(alpha: float) -> None:
    if not 0.0 < alpha < 1.0:  # NaN fails both comparisons: refused too
        raise ValueError("alpha must be in ]0, 1[")


def _check_mode(mode: object) -> None:
    if mode not in MODES:
        raise ValueError(f"unknown mode: {mode!r} (expected 'global' or 'mondrian')")


def _check_labels(labels: Sequence[str]) -> None:
    if len(set(labels)) != len(labels):
        duplicates = sorted({label for label in labels if list(labels).count(label) > 1})
        raise ValueError(f"duplicate labels: {duplicates}")


def _check_probability(value: object, where: str) -> float:
    """A probability in [0, 1] (finite); ``ValueError`` otherwise."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{where}: a probability in [0, 1] is expected")
    number = float(value)
    if not math.isfinite(number) or not 0.0 <= number <= 1.0:
        raise ValueError(f"{where}: a probability in [0, 1] is expected, got {number!r}")
    return number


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
    # A NaN score counts as the maximal nonconformity (0.6.0): NaN broke sorted() and
    # could LOWER the quantile, hence a coverage below 1 - alpha.
    cleaned = [1.0 if math.isnan(score) else score for score in scores]
    return sorted(cleaned)[k - 1]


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
    context: str = ""
    """Fingerprint of the routing context the calibration was measured in (router,
    labels and descriptions, instruction, temperature, bias), see
    :attr:`~petri_decide.routing.gate.DecisionGate.routing_context`. Empty for a
    ``conformal@1`` file (0.5.0) or a calibration fitted without it."""

    def __post_init__(self) -> None:
        """Validate the calibration (0.6.0: the Python API is as strict as the files)."""
        _check_alpha(self.alpha)
        _check_mode(self.mode)
        labels = tuple(self.labels)
        _check_labels(labels)
        needed = set(labels) if self.mode == "mondrian" else {GLOBAL_KEY}
        if not needed <= set(self.qhat):
            raise ValueError("qhat incomplete for the declared labels")
        qhat = {
            str(key): _check_probability(value, f"qhat[{key!r}]")
            for key, value in self.qhat.items()
        }
        counts: dict[str, int] = {}
        for key, value in self.counts.items():
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"counts[{key!r}]: a non-negative integer is expected")
            counts[str(key)] = value
        # Read-only copies: the fingerprint cannot drift after construction.
        object.__setattr__(self, "labels", labels)
        object.__setattr__(self, "qhat", MappingProxyType(qhat))
        object.__setattr__(self, "counts", MappingProxyType(counts))
        object.__setattr__(self, "warnings", tuple(self.warnings))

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
        data: dict[str, Any] = {
            "format": FORMAT if self.context else FORMAT_V1,
            "alpha": self.alpha,
            "mode": self.mode,
            "point": self.point,
            "labels": list(self.labels),
            "qhat": dict(self.qhat),
            "counts": dict(self.counts),
            "warnings": list(self.warnings),
        }
        if self.context:
            data["context"] = self.context
        return data

    @property
    def fingerprint(self) -> str:
        """SHA-256 fingerprint of the calibration (traced in the provenance)."""
        # 0.5.0 format (ASCII), through the package's single canonical JSON (0.6.0, m2).
        payload = canonical_json(self.to_dict(), ensure_ascii=True).encode()
        return "sha256:" + hashlib.sha256(payload).hexdigest()

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ConformalCalibration:
        """Read a calibration back; raises ``ValueError`` if the content is inconsistent.

        Reads ``conformal@2`` (0.6.0) and ``conformal@1`` (0.5.0, no routing context).
        """
        if not isinstance(data, Mapping):
            raise ValueError("calibration: a JSON object is expected")
        check_format(data, "conformal", unknown="unknown calibration format")
        mode = data.get("mode")
        _check_mode(mode)
        raw_labels, raw_qhat = data.get("labels"), data.get("qhat")
        raw_counts = data.get("counts", {})
        if not isinstance(raw_labels, list) or not isinstance(raw_qhat, Mapping):
            raise ValueError("calibration: labels (list) and qhat (object) are expected")
        if not isinstance(raw_counts, Mapping):
            raise ValueError("calibration: counts must be an object")
        context = data.get("context", "")
        if not isinstance(context, str):
            raise ValueError("calibration: context must be a string")
        if not context:
            _warn_no_context("loaded")
        try:
            return cls(
                alpha=float(data["alpha"]),
                mode=mode,  # type: ignore[arg-type]  # checked by _check_mode
                labels=tuple(str(x) for x in raw_labels),
                qhat={str(k): v for k, v in raw_qhat.items()},
                counts={str(k): v for k, v in raw_counts.items()},
                point=str(data.get("point", "")),
                warnings=tuple(str(w) for w in data.get("warnings", ())),
                context=context,
            )
        except (KeyError, TypeError) as exc:
            raise ValueError(f"calibration: invalid content ({type(exc).__name__})") from None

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
    context: str = "",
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
        context: fingerprint of the routing context (``DecisionGate.routing_context``),
            checked when the calibration is loaded (0.6.0). Empty: a ``conformal@1``
            calibration that nothing can check, written with a ``UserWarning`` (second
            round of 0.6.0, RevueCode RC-N2); :func:`calibrate_conformal` always sets it.

    Raises:
        ValueError: ``alpha`` outside ]0, 1[, unknown ``mode``, duplicate labels, unknown
            true label, probability not finite or outside [0, 1], no example.
    """
    _check_alpha(alpha)
    _check_mode(mode)
    labels = tuple(labels)
    _check_labels(labels)
    if not context:
        _warn_no_context("fitted")
    by_label: dict[str, list[float]] = {label: [] for label in labels}
    all_scores: list[float] = []
    for index, (probabilities, truth) in enumerate(samples):
        if truth not in by_label:
            raise ValueError(f"unknown true label: {truth!r}")
        for name, value in probabilities.items():
            _check_probability(value, f"example {index}, probability of {name!r}")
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
        context=context,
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
    """Accuracy on the share routed automatically; ``nan`` if nothing is (0.6.0)."""
    mean_set_size: float
    out_of_scope: int = 0
    """Number of out-of-scope examples evaluated (0.6.1)."""
    out_of_scope_rate: float = math.nan
    """Share of them routed automatically (single-label set, properly calibrated: the
    gate's rule); ``nan`` without any (0.6.1). The empty set is what sends an out-of-scope
    request to the fallback: a smaller ``alpha`` widens the sets and can raise this rate."""


def evaluate_conformal(
    calibration: ConformalCalibration,
    samples: Iterable[tuple[Mapping[str, float], str]],
    *,
    out_of_scope: Iterable[Mapping[str, float]] = (),
) -> ConformalReport:
    """Evaluate a calibration; to do on examples **not** used to calibrate it.

    Args:
        calibration: calibration to evaluate.
        samples: ``(probabilities per label, true label)`` pairs.
        out_of_scope: probabilities of requests that must go to the fallback (0.6.1);
            the report gives the share of them routed automatically.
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
    outside = routed_outside = 0
    for probabilities in out_of_scope:
        predicted = calibration.prediction_set(probabilities)
        outside += 1
        routed_outside += len(predicted) == 1 and predicted[0] not in undercalibrated
    return ConformalReport(
        n=n,
        coverage=covered / n,
        singleton_rate=singletons / n,
        singleton_accuracy=correct / singletons if singletons else math.nan,
        mean_set_size=total_size / n,
        out_of_scope=outside,
        out_of_scope_rate=routed_outside / outside if outside else math.nan,
    )


def _warn_no_context(action: str) -> None:
    """Warn that a calibration without routing context skips the staleness check (RC-N2)."""
    _warnings.warn(
        f"conformal calibration {action} without routing context (conformal@1): a change "
        "of router, labels, instruction, temperature or bias will not be detected; "
        "recalibrate with calibrate_conformal / petri-decide calibrate --conformal",
        UserWarning,
        stacklevel=3,
    )
