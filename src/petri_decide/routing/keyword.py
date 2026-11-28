"""Keyword router: no dependency, deterministic, for prototyping and testing.

``logit(label) = prior(label) + weight × (occurrences of the label's keywords)``, then
softmax. Keywords are word **prefixes**, case-insensitive: ``compar`` matches "compare",
"comparer", "comparaison". A word from ``ambiguity`` divides the logits (temperature),
which lowers the confidence and makes the decision fall below ``tau`` more often.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from functools import lru_cache
from typing import Any, ClassVar

from .labels import LabelSpec

__all__ = [
    "KeywordRouter",
]


@lru_cache(maxsize=4096)
def _prefix_pattern(keyword: str) -> re.Pattern[str]:
    # (?<!\w): the keyword must start a word ("analyse" does not match "psychanalyse").
    return re.compile(r"(?<!\w)" + re.escape(keyword.casefold()))


class KeywordRouter:
    """Keyword router (see the module for the formula).

    Args:
        prior: starting logit per label (default 0).
        weight: weight of one keyword occurrence in the logit (default 3.0).
        ambiguity: words (prefixes) whose presence divides the logits, which lowers the
            confidence.
        ambiguity_temperature: divisor applied to the logits on ambiguity (default 2.0).

    Example:
        >>> from petri_decide import KeywordRouter, LabelSpec
        >>> labels = [
        ...     LabelSpec("simple", "route_simple", keywords=("résum",)),
        ...     LabelSpec("complexe", "route_llm", keywords=("compar",)),
        ... ]
        >>> probabilities = KeywordRouter().probabilities("Compare A et B", labels, "")
        >>> {label: round(p, 3) for label, p in probabilities.items()}
        {'simple': 0.047, 'complexe': 0.953}
    """

    thread_safe: ClassVar[bool] = True
    """0.5.1 (RevueCode M3): pure function of the text, called concurrently by the gates."""

    def __init__(
        self,
        *,
        prior: Mapping[str, float] | None = None,
        weight: float = 3.0,
        ambiguity: Sequence[str] = (),
        ambiguity_temperature: float = 2.0,
    ) -> None:
        if weight <= 0 or ambiguity_temperature <= 0:
            raise ValueError("weight and ambiguity_temperature must be > 0")
        self.prior = dict(prior or {})
        self.weight = weight
        self.ambiguity = tuple(ambiguity)
        self.ambiguity_temperature = ambiguity_temperature

    def probabilities(
        self,
        text: str,
        labels: Sequence[LabelSpec],
        instruction: str,  # noqa: ARG002 (Router protocol: ignored by this router)
    ) -> Mapping[str, float]:
        """Softmax of the logits; ``instruction`` is ignored by this router."""
        folded = text.casefold()
        logits = [
            self.prior.get(label.name, 0.0)
            + self.weight * sum(len(_prefix_pattern(k).findall(folded)) for k in label.keywords)
            for label in labels
        ]
        if any(_prefix_pattern(word).search(folded) for word in self.ambiguity):
            logits = [value / self.ambiguity_temperature for value in logits]
        top = max(logits)
        exps = [math.exp(value - top) for value in logits]
        total = sum(exps)
        return {label.name: e / total for label, e in zip(labels, exps, strict=True)}

    def describe(self) -> dict[str, Any]:
        """Description for the provenance."""
        return {"type": "keyword", "weight": self.weight}
