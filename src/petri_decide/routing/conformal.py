"""Prédiction conforme pour le routage (*split conformal prediction*).

Au lieu d'un seuil ``tau`` choisi à la main, on calibre sur des exemples étiquetés
un seuil qui offre une **garantie statistique** : la bonne route appartient à
l'ensemble prédit avec une probabilité d'au moins ``1 - alpha``, quel que soit le
routeur, tant que les données de production ressemblent aux données de
calibration (échangeabilité).

Règle de décision dans la porte (après retrait des labels interdits par les
contraintes actives) :

* ensemble prédit = un seul label, **correctement calibré** → route automatique ;
* ensemble vide, à plusieurs labels, ou contenant un label **sous-calibré**
  (voir :attr:`ConformalCalibration.undercalibrated`) → ``fallback``.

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


def _check_alpha(alpha: float) -> None:
    if not 0.0 < alpha < 1.0:
        raise ValueError("alpha doit être dans ]0, 1[")


def minimum_calibration_size(alpha: float) -> int:
    """Plus petit nombre d'exemples ``n`` tel que ``⌈(n + 1)(1 - alpha)⌉ ≤ n``.

    En dessous, le quantile conforme vaut ``1.0`` : le seuil est nul et le label n'a
    aucune garantie (19 exemples pour alpha = 0,05 ; 9 pour 0,1 ; 4 pour 0,2).
    """
    _check_alpha(alpha)
    # Arrondi : évite qu'une erreur flottante décale le résultat.
    return math.ceil(round((1.0 - alpha) / alpha, 9))


def conformal_quantile(scores: Sequence[float], alpha: float) -> float:
    """Quantile conforme des scores de non-conformité.

    Rang ``k = ⌈(n + 1)(1 - alpha)⌉`` ; si ``k > n`` il n'y a pas assez d'exemples
    pour garantir la couverture et le quantile vaut ``1.0`` (tous les labels sont
    alors inclus, ce qui envoie au repli : comportement sûr par défaut).
    """
    _check_alpha(alpha)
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

    def __post_init__(self) -> None:
        _check_alpha(self.alpha)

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

    @property
    def undercalibrated(self) -> frozenset[str]:
        """Labels **sans garantie** : tout ensemble prédit qui en contient un part au repli.

        Un label est sous-calibré si son seuil est nul (il est alors toujours dans
        l'ensemble prédit) ou si ``counts`` indique moins de
        :func:`minimum_calibration_size` exemples. Un label absent de ``counts`` compte
        pour 0 exemple ; si ``counts`` est entièrement absent (fichier écrit à la main),
        seul le critère du seuil nul s'applique. En mode ``global``, le critère porte sur
        le seuil commun et le nombre total d'exemples, donc sur tous les labels à la fois.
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
        Path(path).write_text(
            json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
            newline="\n",
        )

    @classmethod
    def load(cls, path: str | Path) -> ConformalCalibration:
        """Lit une calibration écrite par :meth:`save`."""
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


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

    Args:
        samples: paires ``(probabilités par label, label vrai)``.
        labels: labels du point (en mode ``mondrian``, un label avec trop peu
            d'exemples est sous-calibré).
        alpha: taux d'erreur visé ; couverture garantie ``1 - alpha``.
        mode: ``"mondrian"`` (un seuil par label) ou ``"global"`` (un seul seuil).
        point: nom du point, enregistré dans la calibration.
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
    minimum = minimum_calibration_size(alpha)
    if mode == "global":
        qhat = {GLOBAL_KEY: conformal_quantile(all_scores, alpha)}
        if len(all_scores) < minimum:
            warnings.append(
                f"{len(all_scores)} exemples < {minimum} : seuil maximal, tout ira au repli"
            )
    else:
        qhat = {label: conformal_quantile(by_label[label], alpha) for label in labels}
        warnings.extend(
            f"label {label!r} : {counts[label]} exemple(s) < {minimum}, il sera toujours "
            "inclus et tout ensemble qui le contient ira au repli"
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
    """Part routée automatiquement (ensemble à un seul label, correctement calibré)."""
    singleton_accuracy: float
    """Exactitude sur la part routée automatiquement."""
    mean_set_size: float


def evaluate_conformal(
    calibration: ConformalCalibration, samples: Iterable[tuple[Mapping[str, float], str]]
) -> ConformalReport:
    """Évalue une calibration ; à faire sur des exemples **non** utilisés pour la calibrer.

    Args:
        calibration: calibration à évaluer.
        samples: paires ``(probabilités par label, label vrai)``.
    """
    n = covered = singletons = correct = total_size = 0
    undercalibrated = calibration.undercalibrated
    for probabilities, truth in samples:
        predicted = calibration.prediction_set(probabilities)
        n += 1
        covered += truth in predicted
        total_size += len(predicted)
        # Même règle que la porte : un singleton sous-calibré part au repli.
        if len(predicted) == 1 and predicted[0] not in undercalibrated:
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
