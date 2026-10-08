"""État d'un run et vue immuable transmise aux exécutants.

* :class:`Task` est l'état **mutable** d'un run, détenu par le moteur. Seuls les
  hooks (exécutés séquentiellement) le reçoivent.
* :class:`TaskView` est une **copie en lecture seule** donnée à chaque exécutant.
  Plusieurs exécutants pouvant tourner en parallèle (fan-out), aucun ne peut
  modifier l'état partagé : un exécutant renvoie une valeur, et c'est le réseau
  (clé ``store``) qui l'écrit dans ``task.data`` après le lot.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from ..errors import BudgetExceeded


@dataclass(frozen=True)
class Outcome:
    """Issue métier typée renvoyée par un exécutant.

    ``Outcome("refuse", details)`` tire la transition déclarée dans
    ``outcomes: {refuse: ...}``. C'est la façon d'exprimer une **décision métier**
    (refus, montant hors plafond...) sans la déguiser en échec technique.
    """

    name: str
    output: Any = None


class CallCounter:
    """Compte les appels d'un exécutant pendant une transition et applique ``max_calls``."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0

    def charge(self, n: int = 1) -> None:
        """Déclare ``n`` appels ; lève :class:`BudgetExceeded` au-delà de la limite."""
        if n < 0:
            raise ValueError("n doit être positif")
        if self.used + n > self.limit:
            raise BudgetExceeded(f"budget d'appels dépassé ({self.used + n} > {self.limit})")
        self.used += n

    def record(self, n: int) -> None:
        """Enregistre ``n`` appels **déjà effectués**, même au-delà de la limite.

        Pour un exécutant qui ne peut compter qu'après coup (bibliothèque tierce,
        échec en cours d'appel) : le compte reste exact, puis :class:`BudgetExceeded`
        est levée si la limite est dépassée.
        """
        if n < 0:
            raise ValueError("n doit être positif")
        self.used += n
        if self.used > self.limit:
            raise BudgetExceeded(f"budget d'appels dépassé ({self.used} > {self.limit})")


@dataclass(frozen=True)
class TaskView:
    """Vue en lecture seule d'un run, donnée à un exécutant ou à une politique humaine."""

    run_id: str
    transition: str
    text: str
    data: Mapping[str, Any]
    output: Any
    outputs: Mapping[str, Any]
    errors: tuple[str, ...]
    max_calls: int
    _counter: CallCounter = field(repr=False, compare=False)

    def charge(self, n: int = 1) -> None:
        """À appeler avant chaque appel de modèle : fait respecter ``max_calls``.

        Les exécutants fournis l'appellent eux-mêmes. Un exécutant maison qui
        l'appelle bénéficie de la même borne prouvée par ``verify``.
        """
        self._counter.charge(n)

    def record(self, n: int) -> None:
        """Enregistre ``n`` appels déjà effectués (comptés même en cas d'échec ou de
        dépassement) ; lève :class:`BudgetExceeded` si ``max_calls`` est dépassé."""
        self._counter.record(n)

    @property
    def calls_used(self) -> int:
        """Appels déjà déclarés pendant cette transition."""
        return self._counter.used


@dataclass
class Task:
    """État mutable d'un run (détenu par le moteur ; reçu par les hooks)."""

    run_id: str
    text: str
    data: dict[str, Any] = field(default_factory=dict)
    output: Any = None
    outputs: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def view(self, transition: str, max_calls: int) -> tuple[TaskView, CallCounter]:
        """Vue immuable pour un exécutant, avec son compteur d'appels."""
        counter = CallCounter(max_calls)
        snapshot = TaskView(
            run_id=self.run_id,
            transition=transition,
            text=self.text,
            data=MappingProxyType(dict(self.data)),
            output=self.output,
            outputs=MappingProxyType(dict(self.outputs)),
            errors=tuple(self.errors),
            max_calls=max_calls,
            _counter=counter,
        )
        return snapshot, counter
