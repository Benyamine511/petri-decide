"""Routing calibration from labeled examples.

Format of the examples (JSON Lines): one line ``{"text": "...", "label": "..."}``.

**Out-of-scope examples (0.6.1).** ``"label": "fallback"`` (the name the control
``examples`` use) marks a request that must **not** be routed automatically (out of
scope, to a human). The ``tau`` sweep counts such a request routed automatically as an
error and reports their rate (:attr:`TauRow.out_of_scope_rate`); the conformal thresholds
and the temperature are fitted on the labeled requests only, and
:func:`evaluate_gate` reports the share of out-of-scope requests routed. When the point
has a real label named ``fallback``, the examples keep meaning that label.

* :func:`sweep_tau` measures, for each threshold, the share routed automatically
  (*coverage*), the accuracy on that share and the fallback rate;
* :func:`calibrate_conformal` produces a :class:`ConformalCalibration` with a coverage
  guarantee, to evaluate afterwards on a separate set with :func:`evaluate_gate`.

**What is measured: the router alone.** These three functions use the raw router
probabilities (:meth:`DecisionGate.raw_probabilities`: checked contract, **no detector
and no constraint**). The conformal guarantee is about the router: "the true label is in
the predicted set with a probability ≥ 1 - alpha". Constraints are a deterministic rule
applied **afterwards**, in production: a flagged text whose route is forbidden goes to
the fallback (or to the ``redirect``) whatever the threshold. Applying them during
calibration (0.4.0) gave a zero probability to the true label of flagged examples, hence
a nonconformity score of 1: as soon as more than ``alpha`` of the examples were flagged,
the threshold became zero (``qhat = 1``, all labels undercalibrated, everything to the
fallback), and the ``tau`` sweep counted these examples as errors or fallbacks.
Detectors are not run during calibration.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from .adjust import LOG_FLOOR, LabelBias, adjust_probabilities
from .conformal import (
    ConformalCalibration,
    ConformalReport,
    Mode,
    evaluate_conformal,
    fit_conformal,
)
from .gate import DecisionGate
from .point import FALLBACK, routes_automatically

__all__ = [
    "DEFAULT_TAUS",
    "DEFAULT_TEMPERATURES",
    "MIN_RELIABLE_ROUTED",
    "LabeledSample",
    "TauRow",
    "TemperatureFit",
    "calibrate_conformal",
    "evaluate_gate",
    "fit_label_bias",
    "fit_temperature",
    "load_labeled",
    "load_texts",
    "recommend_tau",
    "shared_examples",
    "sweep_tau",
    "usable_count",
    "wilson_lower_bound",
]

DEFAULT_TAUS = tuple(round(0.05 * i, 2) for i in range(1, 20))
DEFAULT_TEMPERATURES = tuple(round(0.05 * i, 2) for i in range(2, 61))
"""Grid searched by :func:`fit_temperature`: 0.10 to 3.00 by steps of 0.05."""


@dataclass(frozen=True)
class LabeledSample:
    """A labeled example."""

    text: str
    label: str


def load_labeled(path: str | Path) -> list[LabeledSample]:
    """Read a JSON Lines file of ``{"text", "label"}``.

    Raises ``ValueError`` (with the line number) if a line is invalid.

    Args:
        path: ``.jsonl`` file of labeled examples.
    """
    samples: list[LabeledSample] = []
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            samples.append(LabeledSample(str(row["text"]), str(row["label"])))
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ValueError(f"{path}:{number}: invalid line ({type(exc).__name__})") from None
    return samples


def load_texts(path: str | Path) -> list[str]:
    """Read the ``text`` of each line of a JSON Lines file (any ``label`` is ignored).

    Raises ``ValueError`` (with the line number) if a line is invalid.

    Args:
        path: ``.jsonl`` file of ``{"text": ...}`` lines, labeled or not.
    """
    texts: list[str] = []
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            texts.append(str(json.loads(line)["text"]))
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ValueError(f"{path}:{number}: invalid line ({type(exc).__name__})") from None
    return texts


def fit_label_bias(gate: DecisionGate, texts: Iterable[str]) -> LabelBias:
    """Per-label offsets that remove the router's systematic preference, without labels.

    ``b_i`` is the mean of ``log p_i`` (clamped at ``1e-12``) over the usable texts, as
    returned by :meth:`DecisionGate.router_probabilities` (before any bias or
    temperature already configured), then centered so that the offsets sum to zero
    (softmax is invariant to a common shift). For a softmax router, subtracting ``b_i``
    is the same as centering each label's logit on its mean over the texts.

    Use texts that look like production traffic; labels are not needed, and any label in
    the file is ignored. Malformed inputs are skipped. Raises ``ValueError`` if no text
    is usable.

    Args:
        gate: gate of the point (its router produces the probabilities).
        texts: unlabeled texts.
    """
    names = gate.point.label_names
    sums = dict.fromkeys(names, 0.0)
    count = 0
    for text in texts:
        if gate.problem(text) is not None:
            continue
        probabilities = gate.router_probabilities(text)
        for name in names:
            sums[name] += math.log(max(probabilities[name], LOG_FLOOR))
        count += 1
    if count == 0:
        raise ValueError("no usable text")
    means = {name: total / count for name, total in sums.items()}
    center = sum(means.values()) / len(means)
    return LabelBias(
        offsets={name: means[name] - center for name in names},
        point=gate.point.name,
        samples=count,
    )


@dataclass(frozen=True)
class TemperatureFit:
    """Result of :func:`fit_temperature`."""

    temperature: float
    """Grid value with the lowest negative log-likelihood."""
    nll: float
    """Mean negative log-likelihood of the true label at ``temperature``."""
    nll_at_1: float
    """Same measure at ``T = 1`` (no temperature), for comparison."""
    samples: int


def fit_temperature(
    gate: DecisionGate,
    samples: Iterable[LabeledSample],
    grid: Sequence[float] = DEFAULT_TEMPERATURES,
) -> TemperatureFit:
    """Temperature that minimizes the negative log-likelihood of the true labels.

    Measured on the router alone (:meth:`DecisionGate.router_probabilities`), with the
    point's ``bias`` applied when it has one, and the ``temperature`` already configured
    ignored. Fit it on a labeled set **separate** from the one used to check the result,
    then recalibrate ``tau`` or the conformal thresholds with the new value: the
    temperature changes the probabilities, not the ranking of the labels.

    Args:
        gate: gate of the point.
        samples: labeled examples (malformed inputs and out-of-scope examples are
            skipped).
        grid: candidate temperatures (each in ``]0, 100]``).
    """
    if not grid:
        raise ValueError("empty temperature grid")
    names = set(gate.point.label_names)
    bias = gate.point.bias or None
    rows: list[tuple[dict[str, float], str]] = []
    for sample in samples:
        if _out_of_scope(gate, sample.label):
            continue  # no true label to fit on (0.6.1)
        if sample.label not in names:
            raise ValueError(f"unknown label for point {gate.point.name!r}: {sample.label!r}")
        if gate.problem(sample.text) is None:
            rows.append((gate.router_probabilities(sample.text), sample.label))
    if not rows:
        raise ValueError("no usable example")

    def nll(temperature: float) -> float:
        total = 0.0
        for probabilities, label in rows:
            adjusted = adjust_probabilities(probabilities, temperature=temperature, bias=bias)
            total -= math.log(max(adjusted[label], LOG_FLOOR))
        return total / len(rows)

    scores = {temperature: nll(temperature) for temperature in grid}
    best = min(grid, key=scores.__getitem__)
    return TemperatureFit(best, scores[best], nll(1.0), len(rows))


@dataclass(frozen=True)
class TauRow:
    """Measurements for a given threshold."""

    tau: float
    coverage: float
    """Share **routed automatically** (probability ≥ tau). Not to be confused with the
    conformal coverage (true label in the predicted set, :class:`ConformalReport`)."""
    accuracy: float
    """Accuracy on the share routed automatically; ``nan`` when nothing is routed (0.6.0:
    0.5.0 said 0.0, which read as "0 % correct")."""
    fallback_rate: float
    routed: int = 0
    """Number of examples routed automatically (0.6.0): basis of :attr:`accuracy_lower`.
    Includes the out-of-scope examples routed (0.6.1), each counted as an error in
    :attr:`accuracy`; :attr:`coverage` and :attr:`fallback_rate` are measured on the
    labeled examples."""
    out_of_scope: int = 0
    """Number of out-of-scope examples (``"label": "fallback"``) evaluated (0.6.1)."""
    out_of_scope_routed: int = 0
    """How many of them would be routed automatically (0.6.1)."""

    @property
    def accuracy_lower(self) -> float:
        """95 % Wilson lower bound of :attr:`accuracy` (0.6.0); 0 if nothing is routed."""
        if self.routed <= 0 or math.isnan(self.accuracy):
            return 0.0
        return wilson_lower_bound(round(self.accuracy * self.routed), self.routed)

    @property
    def auto_rate(self) -> float:
        """Explicit synonym of ``coverage``: share routed automatically."""
        return self.coverage

    @property
    def out_of_scope_rate(self) -> float:
        """Share of the out-of-scope examples routed automatically; ``nan`` without any."""
        if self.out_of_scope <= 0:
            return math.nan
        return self.out_of_scope_routed / self.out_of_scope

    @property
    def out_of_scope_upper(self) -> float:
        """95 % Wilson upper bound of :attr:`out_of_scope_rate`; 1 without any (0.6.1)."""
        if self.out_of_scope <= 0:
            return 1.0
        kept = self.out_of_scope - self.out_of_scope_routed
        return 1.0 - wilson_lower_bound(kept, self.out_of_scope)


def _normalized(text: str) -> str:
    return " ".join(text.split()).casefold()


def usable_count(gate: DecisionGate, samples: Iterable[LabeledSample]) -> int:
    """Number of usable examples (malformed inputs are ignored)."""
    return sum(gate.problem(sample.text) is None for sample in samples)


def shared_examples(
    calibration: Iterable[LabeledSample], evaluation: Iterable[LabeledSample]
) -> list[str]:
    """Texts present in both sets (whitespace and case ignored).

    Evaluating a calibration on its own examples overestimates the coverage: the two sets
    must be **disjoint**.
    """
    seen = {_normalized(sample.text) for sample in calibration}
    shared: dict[str, None] = {}  # ordered set: linear (0.6.0, S7; a list was O(n²))
    for sample in evaluation:
        if _normalized(sample.text) in seen:
            shared.setdefault(sample.text)
    return list(shared)


def _out_of_scope(gate: DecisionGate, label: str) -> bool:
    """``fallback`` marks an out-of-scope example, unless the point has such a label."""
    return label == FALLBACK and FALLBACK not in gate.point.label_names


def _scored_split(
    gate: DecisionGate, samples: Iterable[LabeledSample]
) -> tuple[list[tuple[dict[str, float], str]], list[dict[str, float]]]:
    """Router probabilities of the labeled examples, and of the out-of-scope ones."""
    names = set(gate.point.label_names)
    scored: list[tuple[dict[str, float], str]] = []
    out_of_scope: list[dict[str, float]] = []
    for sample in samples:
        outside = _out_of_scope(gate, sample.label)
        if not outside and sample.label not in names:
            raise ValueError(f"unknown label for point {gate.point.name!r}: {sample.label!r}")
        if gate.problem(sample.text) is not None:
            continue  # a malformed input will never be routed: outside calibration
        # Router alone: no detector and no constraint (see the module docstring).
        probabilities = gate.raw_probabilities(sample.text)
        if outside:
            out_of_scope.append(probabilities)
        else:
            scored.append((probabilities, sample.label))
    if not scored:
        raise ValueError("no usable example")
    return scored, out_of_scope


def _scored(
    gate: DecisionGate, samples: Iterable[LabeledSample]
) -> list[tuple[dict[str, float], str]]:
    return _scored_split(gate, samples)[0]


def sweep_tau(
    gate: DecisionGate, samples: Iterable[LabeledSample], taus: Sequence[float] = DEFAULT_TAUS
) -> list[TauRow]:
    """Coverage, accuracy and fallback rate for each ``tau``, router alone.

    Labels that have their own ``tau`` keep that threshold during the sweep. Constraints
    are not applied (see the module docstring): in production, flagged texts whose route
    is forbidden will additionally go to the fallback. An out-of-scope example
    (``"label": "fallback"``) routed automatically counts as an error (0.6.1).

    Args:
        gate: gate of the point (only its router is used).
        samples: labeled examples, out-of-scope ones included.
        taus: thresholds to try (default: 0.05 to 0.95 by steps of 0.05).
    """
    scored, out_of_scope = _scored_split(gate, samples)
    names = gate.point.label_names

    def routed_label(probabilities: dict[str, float], tau: float) -> str | None:
        best = max(names, key=lambda n: probabilities[n])
        # Same rule and same threshold as the gate (shared functions).
        threshold = gate.point.threshold(best, tau)
        return best if routes_automatically(probabilities[best], threshold) else None

    rows: list[TauRow] = []
    for tau in taus:
        routed = correct = 0
        for probabilities, truth in scored:
            label = routed_label(probabilities, tau)
            if label is not None:
                routed += 1
                correct += label == truth
        leaked = sum(routed_label(p, tau) is not None for p in out_of_scope)
        decided = routed + leaked
        n = len(scored)
        rows.append(
            TauRow(
                tau=tau,
                coverage=routed / n,
                accuracy=correct / decided if decided else math.nan,
                fallback_rate=1.0 - routed / n,
                routed=decided,
                out_of_scope=len(out_of_scope),
                out_of_scope_routed=leaked,
            )
        )
    return rows


MIN_RELIABLE_ROUTED = 30
"""Below this number of automatically routed examples, the measured accuracy is an
unreliable estimate (wide confidence interval)."""


def wilson_lower_bound(successes: int, n: int, z: float = 1.959963984540054) -> float:
    """Lower bound of the Wilson score interval (95 % by default) of a proportion (0.6.0).

    ``0.0`` when ``n == 0``. Example: 9 correct out of 10 → about 0.596; 190 out of 200 →
    about 0.910: the same observed accuracy is far less certain on few examples.
    """
    if n <= 0:
        return 0.0
    if not 0 <= successes <= n:
        raise ValueError("successes must be between 0 and n")
    p = successes / n
    z2 = z * z
    centre = p + z2 / (2 * n)
    margin = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n))
    return max(0.0, (centre - margin) / (1 + z2 / n))


def recommend_tau(
    rows: Sequence[TauRow],
    target_accuracy: float,
    *,
    conservative: bool = True,
    max_out_of_scope_rate: float | None = None,
) -> TauRow | None:
    """Threshold that routes the most requests automatically **while holding** the accuracy.

    Among the :func:`sweep_tau` rows that route at least one example and hold the target,
    returns the one with the highest automatic routing; on a tie, the highest ``tau``
    (more cautious on new data). ``None`` if no threshold reaches the target.

    Since 0.6.0 (RevueCode S4) a row holds the target when the **95 % Wilson lower
    bound** of its accuracy (:attr:`TauRow.accuracy_lower`) reaches it, so that 9 lucky
    examples out of 10 no longer win against 190 out of 200. ``conservative=False``
    restores the 0.5.0 rule (observed accuracy, optimistic on the calibration set).

    Out-of-scope examples (0.6.1) already lower the accuracy when they are routed. Their
    weight depends on their share in the calibration set, so ``max_out_of_scope_rate``
    also caps the share of them routed automatically, whatever their number: the 95 %
    Wilson upper bound (:attr:`TauRow.out_of_scope_upper`), or the observed rate with
    ``conservative=False``. Rows without out-of-scope examples never meet a cap.

    Raises:
        ValueError: ``target_accuracy`` outside ]0, 1]; in conservative mode, a row that
            routes examples but has no :attr:`TauRow.routed` (built by hand, as with
            0.5.0): the Wilson bound needs that count (second round of 0.6.0, RC-N3; it
            silently returned ``None``). Pass ``routed=``, or ``conservative=False``.
    """
    if not 0.0 < target_accuracy <= 1.0:
        raise ValueError("target_accuracy must be in ]0, 1] (for example 0.9)")
    if max_out_of_scope_rate is not None and not 0.0 <= max_out_of_scope_rate < 1.0:
        raise ValueError("max_out_of_scope_rate must be in [0, 1[ (for example 0.05)")
    if conservative and any(r.coverage > 0 and r.routed <= 0 for r in rows):
        raise ValueError(
            "recommend_tau: TauRow without routed (number of examples routed), needed by "
            "the conservative Wilson bound; build the rows with sweep_tau, pass routed=, "
            "or use conservative=False (0.5.0 rule, observed accuracy)"
        )

    def holds(row: TauRow) -> bool:
        measured = row.accuracy_lower if conservative else row.accuracy
        if math.isnan(measured) or measured < target_accuracy - 1e-12:
            return False
        if max_out_of_scope_rate is None:
            return True
        if row.out_of_scope <= 0:
            return False
        leak = row.out_of_scope_upper if conservative else row.out_of_scope_rate
        return leak <= max_out_of_scope_rate + 1e-12

    eligible = [r for r in rows if r.coverage > 0 and holds(r)]
    if not eligible:
        return None
    return max(eligible, key=lambda r: (r.coverage, r.tau))


def calibrate_conformal(
    gate: DecisionGate,
    samples: Iterable[LabeledSample],
    *,
    alpha: float = 0.1,
    mode: Mode = "mondrian",
) -> ConformalCalibration:
    """Calibrate the conformal thresholds of a point on the **raw** probabilities of its router.

    Detectors and constraints are not applied: the coverage guarantee is about the router,
    constraints remain applied to each decision in production.

    Args:
        gate: gate of the point to calibrate (only its router is used).
        samples: labeled examples (:func:`load_labeled`); malformed inputs and
            out-of-scope examples (``"label": "fallback"``, no true label) are set aside,
            an unknown label raises ``ValueError``.
        alpha: target error rate; guaranteed coverage ``1 - alpha``.
        mode: ``"mondrian"`` (one threshold per label) or ``"global"`` (a single one).
    """
    return fit_conformal(
        _scored(gate, samples),
        gate.point.label_names,
        alpha=alpha,
        mode=mode,
        point=gate.point.name,
        context=gate.routing_context,
    )


def evaluate_gate(
    gate: DecisionGate, calibration: ConformalCalibration, samples: Iterable[LabeledSample]
) -> ConformalReport:
    """Evaluate a calibration on a set **separate** from the one used to calibrate it.

    Like the calibration, it measures the router alone (no constraint): the coverage
    obtained is the one the conformal method guarantees.

    Args:
        gate: gate of the point (only its router is used).
        calibration: calibration to evaluate.
        samples: labeled examples **disjoint** from those of the calibration; the
            out-of-scope ones (``"label": "fallback"``) give
            :attr:`~petri_decide.routing.conformal.ConformalReport.out_of_scope_rate`.
    """
    scored, out_of_scope = _scored_split(gate, samples)
    return evaluate_conformal(calibration, scored, out_of_scope=out_of_scope)
