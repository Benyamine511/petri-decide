"""Politiques de revue humaine.

Chaque paire de transitions ``human: approve`` / ``human: reject`` désigne un
``reviewer`` (par défaut ``default``). Chaque relecteur a sa propre politique :
un expert sinistres et un manager ne valident pas les mêmes choses.

Une politique est un appelable ``(TaskView) -> bool`` : ``True`` = approuvé.
En production, branchez votre outil de workflow (ticket, file de validation...).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any, Protocol, runtime_checkable

from ..errors import ConfigError
from ..execution.task import TaskView

DEFAULT_REVIEWER = "default"
HUMAN_TYPES = ("approve_all", "reject_all", "reject_if_matches", "interactive")


@runtime_checkable
class HumanPolicy(Protocol):
    """Contrat d'une politique humaine."""

    def __call__(self, task: TaskView) -> bool:
        """``True`` pour approuver, ``False`` pour rejeter."""
        ...


class ApproveAll:
    """Approuve tout (valeur par défaut, pratique pour les essais)."""

    def __call__(self, task: TaskView) -> bool:  # noqa: ARG002 (protocole HumanPolicy)
        """Toujours ``True``."""
        return True


class RejectAll:
    """Rejette tout."""

    def __call__(self, task: TaskView) -> bool:  # noqa: ARG002 (protocole HumanPolicy)
        """Toujours ``False``."""
        return False


class RejectIfMatches:
    """Rejette si l'expression régulière apparaît dans le texte ou la dernière sortie.

    Args:
        pattern: expression régulière (``re.search``).
    """

    def __init__(self, pattern: str) -> None:
        try:
            self._pattern = re.compile(pattern)
        except re.error as exc:
            raise ConfigError(f"expression régulière invalide : {exc}") from None

    def __call__(self, task: TaskView) -> bool:
        """``False`` si le motif est trouvé."""
        haystack = f"{task.text}\n{task.output if task.output is not None else ''}"
        return self._pattern.search(haystack) is None


class Interactive:
    """Demande la validation dans le terminal (``o``, ``oui``, ``y``, ``yes`` : approuver).

    Args:
        ask: fonction qui pose la question et renvoie la réponse (défaut ``input``) ; ``o``,
            ``oui``, ``y`` ou ``yes`` approuvent.
        show: fonction d'affichage de la tâche (défaut ``print``).
    """

    def __init__(
        self,
        ask: Callable[[str], str] = input,
        show: Callable[[str], None] = print,
    ) -> None:
        self._ask = ask
        self._show = show

    def __call__(self, task: TaskView) -> bool:
        """Affiche la tâche et attend une réponse."""
        self._show(f"[revue {task.transition}] {task.text}")
        if task.output is not None:
            self._show(f"Sortie : {task.output}")
        return self._ask("Approuver ? [o/N] ").strip().casefold() in {"o", "oui", "y", "yes"}


def build_policy(name: str, spec: Mapping[str, Any]) -> HumanPolicy:
    """Instancie la politique du relecteur ``name`` décrite par ``spec``."""
    where = f"humans.{name}"
    kind = spec.get("type", "approve_all")
    allowed = {"type", "pattern"} if kind == "reject_if_matches" else {"type"}
    unknown = sorted(set(spec) - allowed)
    if unknown:
        raise ConfigError(f"{where} : clé(s) inconnue(s) {unknown}")
    if kind == "approve_all":
        return ApproveAll()
    if kind == "reject_all":
        return RejectAll()
    if kind == "interactive":
        return Interactive()
    if kind == "reject_if_matches":
        if "pattern" not in spec:
            raise ConfigError(f"{where}.pattern : obligatoire")
        return RejectIfMatches(str(spec["pattern"]))
    raise ConfigError(f"{where}.type : {kind!r} inconnu (attendu : {', '.join(HUMAN_TYPES)})")
