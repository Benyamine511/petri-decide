"""Exceptions publiques de petri-decide.

Toutes héritent de :class:`PetriDecideError` : un seul ``except`` suffit pour les
attraper toutes. Les messages ne contiennent jamais de données métier brutes
(texte des demandes, sorties des modèles), seulement des noms et des chemins de
configuration, afin de pouvoir être journalisés sans risque.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .verify.report import VerificationReport


class PetriDecideError(Exception):
    """Racine de toutes les erreurs du framework."""


class ConfigError(PetriDecideError):
    """Configuration invalide. Le message indique le chemin de la clé fautive."""


class ContractViolation(PetriDecideError):
    """Un composant branché (routeur, exécutant) ne respecte pas son contrat."""


class MalformedInput(PetriDecideError):
    """Entrée de routage malformée alors qu'aucune transition ``error`` n'est déclarée."""


class ExecutionError(PetriDecideError):
    """Échec récupérable d'un exécutant : le réseau tire alors ``on_failure``.

    À lever depuis un exécutant pour signaler une sortie invalide ou un échec
    attendu (serveur indisponible, validation Pydantic, etc.).
    """


class BudgetExceeded(ExecutionError):
    """Un exécutant a dépassé le nombre d'appels autorisé par ``max_calls``."""


class RunError(PetriDecideError):
    """Le run ne peut pas continuer (échec sans ``on_failure``, garde-fou atteint...)."""


class CheckpointError(PetriDecideError):
    """Checkpoint illisible, incompatible avec la configuration ou non sérialisable."""


class RunLockedError(CheckpointError):
    """Le run est déjà en cours d'exécution (même ``run_id``, ici ou dans un autre processus).

    Rien n'a été exécuté. Attendez la fin de l'autre exécution ; si elle a été
    interrompue, reprenez le run avec ``resume``.
    """


class VerificationError(PetriDecideError):
    """La preuve formelle a échoué alors que ``require_verified`` est actif.

    Le rapport complet reste accessible via l'attribut :attr:`report`.
    """

    def __init__(self, report: VerificationReport) -> None:
        super().__init__(report.summary())
        self.report = report


# Names with the conventional ``Error`` suffix (0.5.0). They are the **same classes**
# (aliases, not subclasses): ``except ContractViolationError`` also catches
# ``ContractViolation`` and vice versa. The historical names stay supported.
ContractViolationError = ContractViolation
MalformedInputError = MalformedInput
BudgetExceededError = BudgetExceeded
