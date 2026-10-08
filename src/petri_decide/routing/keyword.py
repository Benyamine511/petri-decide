"""Routeur par mots-clés : sans dépendance, déterministe, pour prototyper et tester.

``logit(label) = prior(label) + weight × (occurrences des mots-clés du label)``,
puis softmax. Les mots-clés sont des **préfixes** de mots, insensibles à la casse :
``compar`` reconnaît « compare », « comparer », « comparaison ». La présence d'un
mot d'``ambiguity`` divise les logits (température), ce qui abaisse la confiance et
fait plus souvent tomber la décision sous ``tau``.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from functools import lru_cache
from typing import Any

from .labels import LabelSpec


@lru_cache(maxsize=4096)
def _prefix_pattern(keyword: str) -> re.Pattern[str]:
    # (?<!\w) : le mot-clé doit commencer un mot (« analyse » ne matche pas « psychanalyse »).
    return re.compile(r"(?<!\w)" + re.escape(keyword.casefold()))


class KeywordRouter:
    """Routeur à mots-clés (voir le module pour la formule).

    Args:
        prior: logit de départ par label (défaut 0).
        weight: poids d'une occurrence de mot-clé dans le logit (défaut 3.0).
        ambiguity: mots (préfixes) dont la présence divise les logits, ce qui abaisse la
            confiance.
        ambiguity_temperature: diviseur appliqué aux logits en cas d'ambiguïté (défaut 2.0).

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

    def __init__(
        self,
        *,
        prior: Mapping[str, float] | None = None,
        weight: float = 3.0,
        ambiguity: Sequence[str] = (),
        ambiguity_temperature: float = 2.0,
    ) -> None:
        if weight <= 0 or ambiguity_temperature <= 0:
            raise ValueError("weight et ambiguity_temperature doivent être > 0")
        self.prior = dict(prior or {})
        self.weight = weight
        self.ambiguity = tuple(ambiguity)
        self.ambiguity_temperature = ambiguity_temperature

    def probabilities(
        self,
        text: str,
        labels: Sequence[LabelSpec],
        instruction: str,  # noqa: ARG002 (protocole Router : ignorée par ce routeur)
    ) -> Mapping[str, float]:
        """Softmax des logits ; ``instruction`` est ignorée par ce routeur."""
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
        """Description pour la provenance."""
        return {"type": "keyword", "weight": self.weight}
