"""Calibration du routage à partir d'exemples étiquetés.

Format des exemples (JSON Lines) : une ligne ``{"text": "...", "label": "..."}``.

* :func:`sweep_tau` mesure, pour chaque seuil, la part routée automatiquement
  (*couverture*), l'exactitude sur cette part et le taux de repli ;
* :func:`calibrate_conformal` produit une :class:`ConformalCalibration` avec garantie
  de couverture, à évaluer ensuite sur un jeu séparé avec :func:`evaluate_gate`.

**Ce qui est mesuré : le routeur seul.** Ces trois fonctions utilisent les probabilités
brutes du routeur (:meth:`DecisionGate.raw_probabilities` : contrat vérifié, **sans
détecteur ni contrainte**). La garantie conforme porte sur le routeur : « le label vrai
est dans l'ensemble prédit avec une probabilité ≥ 1 - alpha ». Les contraintes sont une
règle déterministe appliquée **après**, en production : un texte signalé dont la route
est interdite part au repli (ou au ``redirect``) quel que soit le seuil. Les appliquer
pendant la calibration (0.4.0) donnait une probabilité nulle au label vrai des exemples
signalés, donc un score de non-conformité de 1 : dès que plus d'``alpha`` des exemples
étaient signalés, le seuil devenait nul (``qhat = 1``, tous les labels sous-calibrés,
tout au repli), et le balayage de ``tau`` comptait ces exemples comme des erreurs ou des
replis. Les détecteurs ne sont pas exécutés pendant la calibration.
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
from .point import routes_automatically

DEFAULT_TAUS = tuple(round(0.05 * i, 2) for i in range(1, 20))
DEFAULT_TEMPERATURES = tuple(round(0.05 * i, 2) for i in range(2, 61))
"""Grid searched by :func:`fit_temperature`: 0.10 to 3.00 by steps of 0.05."""


@dataclass(frozen=True)
class LabeledSample:
    """Un exemple étiqueté."""

    text: str
    label: str


def load_labeled(path: str | Path) -> list[LabeledSample]:
    """Lit un fichier JSON Lines ``{"text", "label"}``.

    Lève ``ValueError`` (avec le numéro de ligne) si une ligne est invalide.

    Args:
        path: fichier ``.jsonl`` d'exemples étiquetés.
    """
    samples: list[LabeledSample] = []
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            samples.append(LabeledSample(str(row["text"]), str(row["label"])))
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ValueError(f"{path}:{number} : ligne invalide ({type(exc).__name__})") from None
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
        samples: labeled examples (malformed inputs are skipped).
        grid: candidate temperatures (each in ``]0, 100]``).
    """
    if not grid:
        raise ValueError("empty temperature grid")
    names = set(gate.point.label_names)
    bias = gate.point.bias or None
    rows: list[tuple[dict[str, float], str]] = []
    for sample in samples:
        if sample.label not in names:
            raise ValueError(f"label inconnu pour le point {gate.point.name!r} : {sample.label!r}")
        if gate.problem(sample.text) is None:
            rows.append((gate.router_probabilities(sample.text), sample.label))
    if not rows:
        raise ValueError("aucun exemple exploitable")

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
    """Mesures pour un seuil donné."""

    tau: float
    coverage: float
    """Part **routée automatiquement** (probabilité ≥ tau). Ne pas confondre avec la
    couverture conforme (label vrai dans l'ensemble prédit, :class:`ConformalReport`)."""
    accuracy: float
    """Exactitude sur la part routée automatiquement."""
    fallback_rate: float

    @property
    def auto_rate(self) -> float:
        """Synonyme explicite de ``coverage`` : part routée automatiquement."""
        return self.coverage


def _normalized(text: str) -> str:
    return " ".join(text.split()).casefold()


def usable_count(gate: DecisionGate, samples: Iterable[LabeledSample]) -> int:
    """Nombre d'exemples exploitables (les entrées malformées sont ignorées)."""
    return sum(gate.problem(sample.text) is None for sample in samples)


def shared_examples(
    calibration: Iterable[LabeledSample], evaluation: Iterable[LabeledSample]
) -> list[str]:
    """Textes présents dans les deux jeux (espaces et casse ignorés).

    Évaluer une calibration sur ses propres exemples surestime la couverture : les deux
    jeux doivent être **disjoints**.
    """
    seen = {_normalized(sample.text) for sample in calibration}
    shared: list[str] = []
    for sample in evaluation:
        key = _normalized(sample.text)
        if key in seen and sample.text not in shared:
            shared.append(sample.text)
    return shared


def _scored(
    gate: DecisionGate, samples: Iterable[LabeledSample]
) -> list[tuple[dict[str, float], str]]:
    names = set(gate.point.label_names)
    scored: list[tuple[dict[str, float], str]] = []
    for sample in samples:
        if sample.label not in names:
            raise ValueError(f"label inconnu pour le point {gate.point.name!r} : {sample.label!r}")
        if gate.problem(sample.text) is not None:
            continue  # une entrée malformée ne sera jamais routée : hors calibration
        # Routeur seul : ni détecteur ni contrainte (voir la docstring du module).
        scored.append((gate.raw_probabilities(sample.text), sample.label))
    if not scored:
        raise ValueError("aucun exemple exploitable")
    return scored


def sweep_tau(
    gate: DecisionGate, samples: Iterable[LabeledSample], taus: Sequence[float] = DEFAULT_TAUS
) -> list[TauRow]:
    """Couverture, exactitude et taux de repli pour chaque ``tau``, routeur seul.

    Les labels qui ont leur propre ``tau`` gardent ce seuil pendant le balayage. Les
    contraintes ne sont pas appliquées (voir la docstring du module) : en production, les
    textes signalés dont la route est interdite iront en plus au repli.

    Args:
        gate: porte du point (seul son routeur est utilisé).
        samples: exemples étiquetés.
        taus: seuils à essayer (défaut : 0.05 à 0.95 par pas de 0.05).
    """
    scored = _scored(gate, samples)
    rows: list[TauRow] = []
    for tau in taus:
        routed = correct = 0
        for probabilities, truth in scored:
            best = max(gate.point.label_names, key=lambda n: probabilities[n])
            # Même règle et même seuil que la porte (fonctions partagées).
            if routes_automatically(probabilities[best], gate.point.threshold(best, tau)):
                routed += 1
                correct += best == truth
        n = len(scored)
        rows.append(
            TauRow(
                tau=tau,
                coverage=routed / n,
                accuracy=correct / routed if routed else 0.0,
                fallback_rate=1.0 - routed / n,
            )
        )
    return rows


MIN_RELIABLE_ROUTED = 30
"""En dessous de ce nombre d'exemples routés automatiquement, l'exactitude mesurée est
une estimation peu fiable (intervalle de confiance large)."""


def recommend_tau(rows: Sequence[TauRow], target_accuracy: float) -> TauRow | None:
    """Seuil qui route le plus de demandes automatiquement **en tenant** l'exactitude visée.

    Parmi les lignes de :func:`sweep_tau` dont l'exactitude sur la part routée est
    ``>= target_accuracy`` (et qui routent au moins un exemple), renvoie celle qui a le
    plus fort routage automatique ; à égalité, le ``tau`` le plus élevé (plus prudent sur
    des données nouvelles). ``None`` si aucun seuil n'atteint la cible.
    """
    if not 0.0 < target_accuracy <= 1.0:
        raise ValueError("target_accuracy doit être dans ]0, 1] (par exemple 0.9)")
    eligible = [r for r in rows if r.coverage > 0 and r.accuracy >= target_accuracy - 1e-12]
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
    """Calibre les seuils conformes d'un point sur les probabilités **brutes** de son routeur.

    Détecteurs et contraintes ne sont pas appliqués : la garantie de couverture porte
    sur le routeur, les contraintes restent appliquées à chaque décision en production.

    Args:
        gate: porte du point à calibrer (seul son routeur est utilisé).
        samples: exemples étiquetés (:func:`load_labeled`) ; les entrées malformées
            sont écartées, un label inconnu lève ``ValueError``.
        alpha: taux d'erreur visé ; couverture garantie ``1 - alpha``.
        mode: ``"mondrian"`` (un seuil par label) ou ``"global"`` (un seul seuil).
    """
    return fit_conformal(
        _scored(gate, samples),
        gate.point.label_names,
        alpha=alpha,
        mode=mode,
        point=gate.point.name,
    )


def evaluate_gate(
    gate: DecisionGate, calibration: ConformalCalibration, samples: Iterable[LabeledSample]
) -> ConformalReport:
    """Évalue une calibration sur un jeu **séparé** de celui qui a servi à la calibrer.

    Comme la calibration, mesure le routeur seul (sans contrainte) : la couverture
    obtenue est celle que garantit la méthode conforme.

    Args:
        gate: porte du point (seul son routeur est utilisé).
        calibration: calibration à évaluer.
        samples: exemples étiquetés **disjoints** de ceux de la calibration.
    """
    return evaluate_conformal(calibration, _scored(gate, samples))
