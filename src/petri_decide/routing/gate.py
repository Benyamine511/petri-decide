"""Porte de décision : transforme les probabilités d'un routeur en une décision sûre.

Pipeline appliqué à **tout** routeur, dans cet ordre :

1. **validation** de l'entrée → transition ``error`` si elle est malformée ;
2. **détecteurs** → drapeaux (par exemple ``pii``) ;
3. **contrat** du routeur : chaque label présent, probabilités dans [0, 1], somme ≤ 1 ;
4. **contraintes** : on calcule l'**union** des labels interdits par toutes les
   contraintes actives (drapeau levé), on met leur probabilité à zéro et on ne la
   transfère sur ``redirect`` que si ce label n'est lui-même pas interdit (sinon elle
   est retirée) ; l'ordre des contraintes ne peut donc pas réintroduire un label interdit ;
5. **sélection** parmi les labels non interdits : s'ils sont **tous** interdits →
   ``fallback`` (raison ``all_forbidden``, en mode tau comme en mode conforme) ; sinon
   prédiction conforme si une calibration est chargée (labels interdits retirés de
   l'ensemble prédit ; ensemble vide, ambigu ou contenant un label sous-calibré →
   ``fallback``), sinon seuil ``tau`` (celui du label s'il en a un) ; en dessous, ou
   probabilité nulle, → ``fallback`` ;
6. **garde-fou final** : si la décision désigne malgré tout un label interdit, elle
   part au ``fallback`` (raison ``forbidden_label``).

Le routeur ne voit jamais le réseau et ne peut donc pas contourner ces règles.
"""

from __future__ import annotations

import math
import re
import threading
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from types import MappingProxyType
from typing import Any

from ..audit.hashing import sha256_text
from ..errors import ConfigError, ContractViolation, MalformedInput
from .adjust import adjust_probabilities, check_bias, check_temperature
from .detectors import Detector
from .labels import Router
from .point import DecisionPoint, routes_automatically

# Raisons de décision, tracées dans l'audit.
CONFIDENT = "confident"
BELOW_TAU = "below_tau"
CONFORMAL_SINGLETON = "conformal_singleton"
CONFORMAL_AMBIGUOUS = "conformal_ambiguous"
CONFORMAL_EMPTY = "conformal_empty"
CONFORMAL_UNDERCALIBRATED = "conformal_undercalibrated"
"""L'ensemble prédit contient un label sans garantie (trop peu d'exemples, seuil nul)."""
MALFORMED = "malformed"
NOT_ENABLED = "not_enabled"
ALL_FORBIDDEN = "all_forbidden"
"""Tous les labels sont interdits par les contraintes actives : repli imposé par une règle
(mode tau ou conforme), à distinguer d'un repli par incertitude (``below_tau``,
``conformal_empty``, ``conformal_ambiguous``, ``conformal_undercalibrated``)."""
FORBIDDEN_LABEL = "forbidden_label"
"""Garde-fou final : la sélection a désigné un label interdit, la décision part au repli."""
ROUTER_ERROR = "router_error"
"""Le routeur a levé une exception ou violé son contrat pendant un run : repli."""

_SUM_TOLERANCE = 1e-6
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_RUN_OF_SPACES = re.compile(r"[ \t]{3,}")


@dataclass(frozen=True)
class Decision:
    """Résultat d'une décision, sans le texte (seulement son empreinte)."""

    point: str
    transition: str
    label: str | None
    score: float | None
    reason: str
    probabilities: Mapping[str, float]
    flags: tuple[str, ...]
    prediction_set: tuple[str, ...] | None
    content_hash: str

    def redirected(self, transition: str, reason: str) -> Decision:
        """Copie redirigée (par exemple vers ``fallback`` si la route n'est pas franchissable)."""
        return replace(self, transition=transition, reason=f"{self.reason}+{reason}")

    def to_dict(self) -> dict[str, Any]:
        """Représentation JSON."""
        data = asdict(self)
        data["probabilities"] = dict(self.probabilities)
        data["flags"] = list(self.flags)
        if self.prediction_set is not None:
            data["prediction_set"] = list(self.prediction_set)
        return data


class DecisionGate:
    """Applique le pipeline de décision d'un :class:`DecisionPoint` avec un routeur.

    Args:
        point: point de décision (labels, seuils, contraintes, détecteurs).
        router: routeur qui fournit les probabilités.
        detectors: détecteurs disponibles ``{nom: texte -> bool}`` ; ceux du point doivent y
            figurer (sinon ``ConfigError``).
    """

    def __init__(
        self, point: DecisionPoint, router: Router, detectors: Mapping[str, Detector]
    ) -> None:
        missing = [name for name in point.detectors if name not in detectors]
        if missing:
            raise ConfigError(
                f"routing.{point.name}.detectors : détecteur(s) inconnu(s) {missing} ; "
                "intégré : pii. Détecteur maison : déclarez-le dans la clé racine detectors "
                f"({missing[0]}: {{class: 'module:Classe', options: {{...}}}} ou "
                "{callable: 'module:fonction'}), ou passez Orchestrator(detectors=...)"
            )
        try:
            check_temperature(point.temperature, f"routing.{point.name}.temperature")
            if point.bias:
                check_bias(point.bias, point.label_names, f"routing.{point.name}.bias")
        except ValueError as exc:
            raise ConfigError(str(exc)) from None
        self.point = point
        self.router = router
        self._detectors = {name: detectors[name] for name in point.detectors}
        # Certains modèles ne sont pas sûrs en multi-thread : un verrou par point suffit.
        self._lock = threading.Lock()

    @property
    def detectors(self) -> Mapping[str, Detector]:
        """Detectors run by this point, by name (read-only view)."""
        return MappingProxyType(self._detectors)

    # -- étapes du pipeline ---------------------------------------------------

    def problem(self, text: object) -> str | None:
        """Raison pour laquelle l'entrée est malformée, ou ``None`` si elle est valide."""
        if not isinstance(text, str):
            return "entrée non textuelle"
        if not text.strip():
            return "entrée vide"
        if len(text) > self.point.max_chars:
            return f"entrée trop longue (> {self.point.max_chars} caractères)"
        if _CONTROL_CHARS.search(text):
            return "caractères de contrôle"
        if self.point.whitespace_is_corruption and _RUN_OF_SPACES.search(text):
            return "espaces multiples (entrée corrompue)"
        return None

    def _checked(self, raw: Mapping[str, float]) -> dict[str, float]:
        names = self.point.label_names
        if not isinstance(raw, Mapping):
            raise ContractViolation(
                f"routeur du point {self.point.name!r} : un mapping est attendu"
            )
        missing = sorted(set(names) - set(raw))
        extra = sorted(set(raw) - set(names))
        if missing or extra:
            raise ContractViolation(
                f"routeur du point {self.point.name!r} : "
                f"labels manquants {missing}, inconnus {extra}"
            )
        checked: dict[str, float] = {}
        for name in names:
            value = raw[name]
            is_number = isinstance(value, int | float) and not isinstance(value, bool)
            if not is_number or not math.isfinite(value) or not 0.0 <= value <= 1.0:
                raise ContractViolation(
                    f"routeur du point {self.point.name!r} : probabilité invalide pour {name!r}"
                )
            checked[name] = float(value)
        if sum(checked.values()) > 1.0 + _SUM_TOLERANCE:
            raise ContractViolation(f"routeur du point {self.point.name!r} : somme > 1")
        return checked

    def forbidden(self, flags: Sequence[str]) -> frozenset[str]:
        """Union des labels interdits par les contraintes actives (dont le drapeau est levé)."""
        return frozenset(
            label
            for constraint in self.point.constraints
            if constraint.when in flags
            for label in constraint.forbid
        )

    def router_probabilities(self, text: str) -> dict[str, float]:
        """Router output with its contract checked, **before** bias and temperature.

        This is what :func:`~petri_decide.routing.calibration.fit_label_bias` measures.
        """
        with self._lock:
            raw = self.router.probabilities(text, self.point.labels, self.point.instruction)
        return self._checked(raw)

    def raw_probabilities(self, text: str) -> dict[str, float]:
        """Probabilités du **routeur seul**, contrat vérifié, sans détecteur ni contrainte.

        The optional ``bias`` and ``temperature`` of the point (0.5.0, see
        :mod:`petri_decide.routing.adjust`) are applied; without them the router output
        is returned unchanged.

        C'est ce que la calibration mesure (:mod:`petri_decide.routing.calibration`) : la
        garantie conforme porte sur le routeur (« le label vrai est dans l'ensemble
        prédit ») ; les contraintes sont une règle déterministe appliquée ensuite, en
        production, par :meth:`decide`. Calibrer après contraintes donnait une probabilité
        nulle au label vrai des exemples signalés, donc un seuil faussé (0.4.0).
        """
        checked = self.router_probabilities(text)
        point = self.point
        if point.temperature == 1.0 and not point.bias:
            return checked
        return adjust_probabilities(checked, temperature=point.temperature, bias=point.bias)

    def score(self, text: str) -> tuple[dict[str, float], tuple[str, ...]]:
        """Probabilités après contrat **et contraintes**, et drapeaux levés (production).

        Ce n'est pas ce que la calibration utilise : voir :meth:`raw_probabilities`.
        """
        flags = tuple(name for name, detector in self._detectors.items() if detector(text))
        return self._constrained(self.raw_probabilities(text), flags), flags

    def _constrained(self, checked: Mapping[str, float], flags: Sequence[str]) -> dict[str, float]:
        """Applique toutes les contraintes actives **ensemble** (indépendamment de leur ordre).

        1. union des labels interdits par les contraintes actives → probabilité 0 ;
        2. la masse **d'origine** de chaque label interdit est transférée une seule fois,
           sur le ``redirect`` de la première contrainte active qui l'interdit, et
           seulement si ce ``redirect`` n'est pas lui-même interdit ; sinon elle est
           retirée (ce qui pousse vers le repli). La somme ne peut donc pas augmenter.
        """
        forbidden = self.forbidden(flags)
        probabilities = dict(checked)
        if not forbidden:
            return probabilities
        for label in forbidden:
            probabilities[label] = 0.0
        moved: set[str] = set()
        for constraint in self.point.constraints:
            if constraint.when not in flags:
                continue
            for label in constraint.forbid:
                if label in moved:
                    continue
                moved.add(label)
                target = constraint.redirect
                if target is not None and target not in forbidden:
                    probabilities[target] += checked[label]
        return probabilities

    # -- décision ----------------------------------------------------------------

    def decide(self, text: object) -> Decision:
        """Décision complète pour ``text`` (voir le pipeline du module)."""
        point = self.point
        content_hash = sha256_text(text if isinstance(text, str) else repr(text))
        problem = self.problem(text)
        if problem is not None:
            if point.error is None:
                raise MalformedInput(f"point {point.name!r} : {problem}")
            return Decision(
                point.name, point.error, None, None, MALFORMED, {}, (), None, content_hash
            )

        assert isinstance(text, str)  # garanti par problem()
        probabilities, flags = self.score(text)
        forbidden = self.forbidden(flags)
        return _enforce_forbidden(
            self._select(probabilities, flags, forbidden, content_hash), forbidden, point.fallback
        )

    def _select(
        self,
        probabilities: dict[str, float],
        flags: tuple[str, ...],
        forbidden: frozenset[str],
        content_hash: str,
    ) -> Decision:
        """Choix de la route parmi les labels **non interdits**."""
        point = self.point
        allowed = tuple(name for name in point.label_names if name not in forbidden)

        if not allowed:
            # Repli imposé par une règle, pas par l'incertitude : même raison en mode
            # tau et en mode conforme (en 0.4.0, le mode conforme disait conformal_empty).
            return Decision(
                point.name,
                point.fallback,
                None,
                max(probabilities.values()),
                ALL_FORBIDDEN,
                probabilities,
                flags,
                () if point.conformal is not None else None,
                content_hash,
            )

        if point.conformal is not None:
            raw_set = point.conformal.prediction_set(probabilities)
            undercalibrated = point.conformal.undercalibrated
            # Un label interdit ne peut pas être une route : il sort de l'ensemble prédit.
            predicted = tuple(name for name in raw_set if name not in forbidden)
            if any(name in undercalibrated for name in raw_set):
                # Vérifié AVANT le retrait des labels interdits : un label sous-calibré
                # (seuil nul, toujours inclus) envoie au repli, comme documenté.
                reason = CONFORMAL_UNDERCALIBRATED
            elif not predicted:
                reason = CONFORMAL_EMPTY
            elif len(predicted) > 1:
                reason = CONFORMAL_AMBIGUOUS
            else:
                label = point.label(predicted[0])
                return Decision(
                    point.name,
                    label.transition,
                    label.name,
                    probabilities[label.name],
                    CONFORMAL_SINGLETON,
                    probabilities,
                    flags,
                    predicted,
                    content_hash,
                )
            best = max(point.label_names, key=lambda n: probabilities[n])
            return Decision(
                point.name,
                point.fallback,
                None,
                probabilities[best],
                reason,
                probabilities,
                flags,
                predicted,
                content_hash,
            )

        # max() garde le premier en cas d'égalité : l'ordre de déclaration départage.
        best = max(allowed, key=lambda n: probabilities[n])
        label = point.label(best)
        if not routes_automatically(probabilities[best], point.threshold(best)):
            return Decision(
                point.name,
                point.fallback,
                None,
                probabilities[best],
                BELOW_TAU,
                probabilities,
                flags,
                None,
                content_hash,
            )
        return Decision(
            point.name,
            label.transition,
            label.name,
            probabilities[best],
            CONFIDENT,
            probabilities,
            flags,
            None,
            content_hash,
        )


def _enforce_forbidden(decision: Decision, forbidden: frozenset[str], fallback: str) -> Decision:
    """Garde-fou final : une décision ne peut jamais désigner un label interdit."""
    if decision.label is None or decision.label not in forbidden:
        return decision
    return replace(
        decision,
        transition=fallback,
        label=None,
        reason=f"{decision.reason}+{FORBIDDEN_LABEL}",
    )
