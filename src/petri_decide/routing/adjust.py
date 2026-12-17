"""Optional post-processing of router probabilities: per-label bias and temperature.

A zero-shot router often favors some labels whatever the text (a generic name, a long
description). Two opt-in corrections are applied by :class:`~petri_decide.routing.gate.DecisionGate`
to the checked router probabilities, **before** detectors, constraints, the conformal
prediction set and the ``tau`` threshold:

* ``bias``: one offset ``b_i`` per label, subtracted in log space. Fitted without labels
  by :func:`~petri_decide.routing.calibration.fit_label_bias` (``petri-decide fit-bias``):
  ``b_i`` is the mean of ``log p_i`` over unlabeled texts, which equals centering each
  label's logit on its mean for a softmax router;
* ``temperature``: ``T > 0`` divides the log-probabilities; ``T < 1`` sharpens,
  ``T > 1`` flattens. ``T = 1`` changes nothing.

For a softmax router this is exactly ``softmax((z - b) / T)``. For any router the total
mass is kept (``sum(p') == sum(p)``, so the "sum <= 1" contract still holds), a label
with probability 0 stays at 0, and with the defaults (no bias, ``T = 1``) the
probabilities are returned unchanged, bit for bit.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..persistence.formats import check_format

__all__ = [
    "BIAS_FORMAT",
    "LOG_FLOOR",
    "MAX_TEMPERATURE",
    "LabelBias",
    "adjust_probabilities",
    "check_bias",
    "check_temperature",
]

BIAS_FORMAT = "petri-decide/label-bias@1"
LOG_FLOOR = 1e-12
"""Probabilities are clamped to this value before ``log`` when fitting a bias."""
MAX_TEMPERATURE = 100.0


def check_temperature(value: object, where: str = "temperature") -> float:
    """``value`` as a float in ``]0, 100]``; ``ValueError`` otherwise."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{where}: a number in ]0, {MAX_TEMPERATURE:g}] is expected")
    number = float(value)
    if not math.isfinite(number) or not 0.0 < number <= MAX_TEMPERATURE:
        raise ValueError(f"{where}: a number in ]0, {MAX_TEMPERATURE:g}] is expected")
    return number


def check_bias(
    values: Mapping[str, object], labels: Sequence[str], where: str = "bias"
) -> dict[str, float]:
    """Per-label offsets: exactly the point labels, finite numbers; ``ValueError`` otherwise."""
    missing = sorted(set(labels) - set(values))
    extra = sorted(set(values) - set(labels))
    if missing or extra:
        raise ValueError(f"{where}: missing labels {missing}, unknown labels {extra}")
    checked: dict[str, float] = {}
    for name in labels:
        value = values[name]
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"{where}.{name}: a number is expected")
        if not math.isfinite(value):
            raise ValueError(f"{where}.{name}: a finite number is expected")
        checked[name] = float(value)
    return checked


def adjust_probabilities(
    probabilities: Mapping[str, float],
    *,
    temperature: float = 1.0,
    bias: Mapping[str, float] | None = None,
) -> dict[str, float]:
    """``p'_i = S * w_i / sum(w)`` with ``log w_i = (log p_i - b_i) / T`` and ``S = sum(p)``.

    Labels with ``p_i = 0`` keep 0. Returns a copy of ``probabilities`` unchanged when
    there is nothing to do (``T = 1`` and no bias) or when every probability is 0.

    >>> sharp = adjust_probabilities({"a": 0.6, "b": 0.2}, temperature=0.5)
    >>> {name: round(p, 6) for name, p in sharp.items()}
    {'a': 0.72, 'b': 0.08}
    >>> fair = adjust_probabilities({"a": 0.5, "b": 0.5}, bias={"a": 0.0, "b": math.log(4)})
    >>> {name: round(p, 6) for name, p in fair.items()}
    {'a': 0.8, 'b': 0.2}
    """
    result = dict(probabilities)
    if temperature == 1.0 and not bias:
        return result
    total = sum(result.values())
    logs = {
        name: math.log(p) - (bias.get(name, 0.0) if bias else 0.0)
        for name, p in result.items()
        if p > 0.0
    }
    if not logs or total <= 0.0:
        return result
    top = max(logs.values())
    # Shift BEFORE dividing by T (0.6.0): (log p - top) <= 0, so an extreme T or bias
    # gives exp(-inf) = 0 or exp(0) = 1, never inf - inf = NaN (which min(1.0, nan) used
    # to turn into 1.0: a label at 0 could then be routed, sum up to 3).
    weights = {name: math.exp((value - top) / temperature) for name, value in logs.items()}
    norm = sum(weights.values())  # >= 1: the top label weighs exp(0) = 1
    for name in result:
        share = weights.get(name, 0.0) / norm
        result[name] = min(1.0, total * share)
    return result


@dataclass(frozen=True)
class LabelBias:
    """Per-label offsets fitted on unlabeled texts (JSON file read by the ``bias`` key)."""

    offsets: Mapping[str, float]
    point: str = ""
    samples: int = 0
    """Number of texts used for the fit (malformed inputs are skipped)."""

    def to_dict(self) -> dict[str, Any]:
        """Stable JSON representation."""
        return {
            "format": BIAS_FORMAT,
            "point": self.point,
            "samples": self.samples,
            "offsets": dict(self.offsets),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> LabelBias:
        """Read a bias back; ``ValueError`` if the content is inconsistent."""
        if not isinstance(data, Mapping):
            raise ValueError("unknown label bias format")
        check_format(data, "label-bias", unknown="unknown label bias format")
        offsets = data.get("offsets")
        if not isinstance(offsets, Mapping):
            raise ValueError("offsets: a mapping is expected")
        checked = check_bias(offsets, [str(name) for name in offsets], "offsets")
        return cls(
            offsets=checked,
            point=str(data.get("point", "")),
            samples=int(data.get("samples", 0)),
        )

    def save(self, path: str | Path) -> None:
        """Write the bias as JSON."""
        Path(path).write_text(
            json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
            newline="\n",
        )

    @classmethod
    def load(cls, path: str | Path) -> LabelBias:
        """Read a bias written by :meth:`save`."""
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
