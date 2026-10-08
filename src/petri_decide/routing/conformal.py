"""Prédiction conforme pour le routage (*split conformal prediction*).

Au lieu d'un seuil ``tau`` choisi à la main, on calibre sur des exemples étiquetés
un seuil qui offre une **garantie statistique** : la bonne route appartient à
l'ensemble prédit avec une probabilité d'au moins ``1 - alpha``, quel que soit le
routeur, tant que les données de production ressemblent aux données de
calibration (échangeabilité).

Règle de décision dans la porte :

* ensemble prédit = un seul label → route automatique ;
* ensemble vide ou à plusieurs labels → ``fallback`` (revue humaine en général).

Deux modes :

* ``global`` : un seul seuil, garantie de couverture **en moyenne** ;
* ``mondrian`` : un seuil par label vrai, garantie **par label** (à préférer pour
  les routes critiques, mais il faut assez d'exemples de chaque label).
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


def conformal_quantile(scores: Sequence[float], alpha: float) -> float:
    """Quantile conforme des scores de non-conformité.

    Rang ``k = ⌈(n + 1)(1 - alpha)⌉`` ; si ``k > n`` il n'y a pas assez d'exemples
    pour garantir la couverture et le quantile vaut ``1.0`` (tous les labels sont
    alors inclus, ce qui envoie au repli : comportement sûr par défaut).
    """
    if not 0.0 < alpha < 1.0:
        raise ValueError("alpha doit être dans ]0, 1[")
    n = len(scores)
    if n == 0:
        return 1.0
    # Arrondi : évite qu'une erreur flottante (9.000000000000002) décale le rang.
    k = math.ceil(round((n + 1) * (1.0 - alpha), 9))
    if k > n:
        return 1.0
    return sorted(scores)[k - 1]


@dataclass(frozen=True)
class ConformalCalibration:
    """Seuils conformes d'un point de décision (sérialisable en JSON)."""

    alpha: float
    mode: Mode
    labels: tuple[str, ...]
    qhat: Mapping[str, float]
    counts: Mapping[str, int]
    point: str = ""
    warnings: tuple[str, ...] = field(default=())

    def threshold(self, label: str) -> float:
        """Probabilité minimale pour qu'un label entre dans l'ensemble prédit."""
        q = self.qhat[label] if self.mode == "mondrian" else self.qhat[GLOBAL_KEY]
        return 1.0 - q

    def prediction_set(self, probabilities: Mapping[str, float]) -> tuple[str, ...]:
        """Labels retenus : ceux dont la probabilité atteint leur seuil."""
        return tuple(
            label
            for label in self.labels
            if probabilities.get(label, 0.0) >= self.threshold(label) - _EPS
        )

    def to_dict(self) -> dict[str, Any]:
        """Représentation JSON stable."""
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
        """Empreinte SHA-256 de la calibration (tracée dans la provenance)."""
        payload = json.dumps(self.to_dict(), sort_keys=True).encode()
        return "sha256:" + hashlib.sha256(payload).hexdigest()

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ConformalCalibration:
        """Relit une calibration ; lève ``ValueError`` si le contenu est incohérent."""
        if data.get("format") != "petri-decide/conformal@1":
            raise ValueError("format de calibration inconnu")
        mode = data["mode"]
        if mode not in ("global", "mondrian"):
            raise ValueError(f"mode inconnu : {mode!r}")
        labels = tuple(str(x) for x in data["labels"])
        qhat = {str(k): float(v) for k, v in data["qhat"].items()}
        needed = set(labels) if mode == "mondrian" else {GLOBAL_KEY}
        if not needed <= set(qhat):
            raise ValueError("qhat incomplet pour les labels déclarés")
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
        """Écrit la calibration en JSON."""
        Path(path).write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n")

    @classmethod
    def load(cls, path: str | Path) -> ConformalCalibration:
        """Lit une calibration écrite par :meth:`save`."""
        return cls.from_dict(json.loads(Path(path).read_text()))


def fit_conformal(
    samples: Iterable[tuple[Mapping[str, float], str]],
    labels: Sequence[str],
    *,
    alpha: float = 0.1,
    mode: Mode = "mondrian",
    point: str = "",
) -> ConformalCalibration:
    """Calibre les seuils à partir de ``(probabilités, label vrai)``.

    Le score de non-conformité d'un exemple est ``1 - p(label vrai)``. Utilisez des
    exemples **jamais vus** pendant la mise au point des descriptions de labels.
    """
    labels = tuple(labels)
    by_label: dict[str, list[float]] = {label: [] for label in labels}
    all_scores: list[float] = []
    for probabilities, truth in samples:
        if truth not in by_label:
            raise ValueError(f"label vrai inconnu : {truth!r}")
        score = 1.0 - float(probabilities.get(truth, 0.0))
        by_label[truth].append(score)
        all_scores.append(score)
    if not all_scores:
        raise ValueError("aucun exemple de calibration")

    counts = {label: len(scores) for label, scores in by_label.items()}
    warnings: list[str] = []
    minimum = math.ceil(round((1.0 - alpha) / alpha, 9))  # plus petit n avec ⌈(n+1)(1-α)⌉ ≤ n
    if mode == "global":
        qhat = {GLOBAL_KEY: conformal_quantile(all_scores, alpha)}
        if len(all_scores) < minimum:
            warnings.append(
                f"{len(all_scores)} exemples < {minimum} : seuil maximal, tout ira au repli"
            )
    else:
        qhat = {label: conformal_quantile(by_label[label], alpha) for label in labels}
        warnings.extend(
            f"label {label!r} : {counts[label]} exemple(s) < {minimum}, il sera toujours inclus"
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
    """Mesures d'une calibration sur un jeu d'évaluation séparé."""

    n: int
    coverage: float
    """Part des exemples dont le label vrai est dans l'ensemble prédit (cible ≥ 1 - α)."""
    singleton_rate: float
    """Part routée automatiquement (ensemble à un seul label)."""
    singleton_accuracy: float
    """Exactitude sur la part routée automatiquement."""
    mean_set_size: float


def evaluate_conformal(
    calibration: ConformalCalibration, samples: Iterable[tuple[Mapping[str, float], str]]
) -> ConformalReport:
    """Évalue une calibration ; à faire sur des exemples **non** utilisés pour la calibrer."""
    n = covered = singletons = correct = total_size = 0
    for probabilities, truth in samples:
        predicted = calibration.prediction_set(probabilities)
        n += 1
        covered += truth in predicted
        total_size += len(predicted)
        if len(predicted) == 1:
            singletons += 1
            correct += predicted[0] == truth
    if n == 0:
        raise ValueError("aucun exemple d'évaluation")
    return ConformalReport(
        n=n,
        coverage=covered / n,
        singleton_rate=singletons / n,
        singleton_accuracy=correct / singletons if singletons else 0.0,
        mean_set_size=total_size / n,
    )
