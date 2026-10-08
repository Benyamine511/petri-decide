"""Calibration du routage à partir d'exemples étiquetés.

Format des exemples (JSON Lines) : une ligne ``{"text": "...", "label": "..."}``.

* :func:`sweep_tau` mesure, pour chaque seuil, la part routée automatiquement
  (*couverture*), l'exactitude sur cette part et le taux de repli ;
* :func:`calibrate_conformal` produit une :class:`ConformalCalibration` avec garantie
  de couverture, à évaluer ensuite sur un jeu séparé avec :func:`evaluate_gate`.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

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


@dataclass(frozen=True)
class LabeledSample:
    """Un exemple étiqueté."""

    text: str
    label: str


def load_labeled(path: str | Path) -> list[LabeledSample]:
    """Lit un fichier JSON Lines ``{"text", "label"}``.

    Lève ``ValueError`` (avec le numéro de ligne) si une ligne est invalide.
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
        probabilities, _ = gate.score(sample.text)
        scored.append((probabilities, sample.label))
    if not scored:
        raise ValueError("aucun exemple exploitable")
    return scored


def sweep_tau(
    gate: DecisionGate, samples: Iterable[LabeledSample], taus: Sequence[float] = DEFAULT_TAUS
) -> list[TauRow]:
    """Couverture, exactitude et taux de repli pour chaque ``tau``.

    Les labels qui ont leur propre ``tau`` gardent ce seuil pendant le balayage.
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
    """Calibre les seuils conformes d'un point à partir de ses propres probabilités."""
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
    """Évalue une calibration sur un jeu **séparé** de celui qui a servi à la calibrer."""
    return evaluate_conformal(calibration, _scored(gate, samples))
