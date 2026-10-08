"""État d'un run et vue immuable transmise aux exécutants.

* :class:`Task` est l'état **mutable** d'un run, détenu par le moteur. Seuls les
  hooks (exécutés séquentiellement) le reçoivent.
* :class:`TaskView` est une **copie en lecture seule** donnée à chaque exécutant.
  Plusieurs exécutants pouvant tourner en parallèle (fan-out), aucun ne peut
  modifier l'état partagé : un exécutant renvoie une valeur, et c'est le réseau
  (clé ``store``) qui l'écrit dans ``task.data`` après le lot.

La lecture seule est **profonde** : les dictionnaires et listes imbriqués de la vue
sont des :class:`FrozenDict` / :class:`FrozenList` (sous-classes de ``dict`` / ``list``,
donc ``json.dumps``, ``isinstance`` et ``dict(...)`` fonctionnent, mais toute
modification lève ``TypeError``), les ensembles deviennent des ``frozenset`` et les
autres objets (modèles Pydantic...) sont des **copies** propres à la vue.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from ..errors import BudgetExceeded

_READONLY = (
    "vue en lecture seule (TaskView) : un exécutant ne modifie pas l'état du run, il "
    "renvoie une valeur ; déclarez `store: cle` sur la transition pour l'écrire dans "
    "task.data (copie modifiable : dict(valeur), list(valeur) ou copy.deepcopy(valeur))"
)


def _readonly(self: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: ARG001 (toute signature)
    raise TypeError(_READONLY)


class FrozenDict(dict[Any, Any]):
    """``dict`` en lecture seule (vue d'exécutant) ; ``dict(d)`` : copie modifiable."""

    __slots__ = ()
    __setitem__ = __delitem__ = __ior__ = _readonly
    clear = pop = popitem = setdefault = update = _readonly

    def __reduce__(self) -> Any:  # copy / deepcopy / pickle : un dict ordinaire
        return (dict, (dict(self),))


class FrozenList(list[Any]):
    """``list`` en lecture seule (vue d'exécutant) ; ``list(l)`` : copie modifiable."""

    __slots__ = ()
    __setitem__ = __delitem__ = __iadd__ = __imul__ = _readonly
    append = extend = insert = pop = remove = clear = sort = reverse = _readonly

    def __reduce__(self) -> Any:
        return (list, (list(self),))


_IMMUTABLE = (str, bytes, int, float, complex, bool, type(None), frozenset)


def freeze(value: Any) -> Any:
    """Copie profondément immuable de ``value`` (voir le module)."""
    if isinstance(value, _IMMUTABLE):
        return value
    if isinstance(value, Mapping):
        return FrozenDict({k: freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return FrozenList(freeze(v) for v in value)
    if isinstance(value, tuple) and not hasattr(value, "_fields"):
        return tuple(freeze(v) for v in value)
    if isinstance(value, set):
        return frozenset(value)
    try:  # objet quelconque (modèle Pydantic, dataclass...) : copie propre à la vue
        return copy.deepcopy(value)
    except Exception:  # noqa: BLE001 (objet non copiable, verrou, connexion... : partagé tel quel)
        return value


@dataclass(frozen=True)
class Outcome:
    """Issue métier typée renvoyée par un exécutant.

    ``Outcome("refuse", details)`` tire la transition déclarée dans
    ``outcomes: {refuse: ...}``. C'est la façon d'exprimer une **décision métier**
    (refus, montant hors plafond...) sans la déguiser en échec technique.

    Example:
        >>> def payer(task):
        ...     if task.data["montant"] > 1000:
        ...         return Outcome("plafond", {"montant": task.data["montant"]})
        ...     return {"virement": task.data["montant"]}
    """

    name: str
    output: Any = None


class CallCounter:
    """Compte les appels d'un exécutant pendant une transition et applique ``max_calls``.

    Args:
        limit: nombre maximal d'appels (``max_calls`` de l'exécution).
    """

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
        """Enregistre ``n`` appels déjà effectués.

        Ils sont comptés même en cas d'échec ou de dépassement ; lève
        :class:`BudgetExceeded` si ``max_calls`` est dépassé.
        """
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
            data=MappingProxyType({k: freeze(v) for k, v in self.data.items()}),
            output=freeze(self.output),
            outputs=MappingProxyType({k: freeze(v) for k, v in self.outputs.items()}),
            errors=tuple(self.errors),
            max_calls=max_calls,
            _counter=counter,
        )
        return snapshot, counter
