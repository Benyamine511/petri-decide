"""Public exceptions of petri-decide.

All derive from :class:`PetriDecideError`: a single ``except`` catches them all. Messages
never contain raw business data (request texts, model outputs), only names and
configuration paths, so they can be logged safely.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

__all__ = [
    "AutoApprovalWarning",
    "BudgetExceeded",
    "BudgetExceededError",
    "CheckpointError",
    "CheckpointIntegrityWarning",
    "ConfigError",
    "ContractViolation",
    "ContractViolationError",
    "EgressBlocked",
    "EgressBlockedError",
    "ExecutionError",
    "MalformedInput",
    "MalformedInputError",
    "NotExecuted",
    "NotExecutedError",
    "OutcomeUnknown",
    "OutcomeUnknownError",
    "PetriDecideError",
    "ReceiptError",
    "RunError",
    "RunLockedError",
    "SupplyChainWarning",
    "VerificationError",
]

if TYPE_CHECKING:
    from .verify.report import VerificationReport


class PetriDecideError(Exception):
    """Root of all the framework's errors."""


class ConfigError(PetriDecideError):
    """Invalid configuration. The message gives the path of the faulty key."""


class ContractViolation(PetriDecideError):
    """A plugged-in component (router, executor) does not respect its contract."""


class MalformedInput(PetriDecideError):
    """Malformed routing input while no ``error`` transition is declared."""


class ExecutionError(PetriDecideError):
    """Recoverable failure of an executor: the net then fires ``on_failure``.

    Raise it from an executor to report an invalid output or an expected failure (server
    unavailable, Pydantic validation, etc.).
    """


class BudgetExceeded(ExecutionError):
    """An executor exceeded the number of calls allowed by ``max_calls``."""


class EgressBlocked(ExecutionError):
    """The egress guard refused to send a content to an LLM executor (0.6.0).

    A protective detector raised a flag on the exact content about to be sent; nothing
    was sent. The message names the flags, never the content.
    """


class NotExecuted(ExecutionError):
    """Raised by an executor to state that its external effect certainly did not happen.

    Behind :class:`~petri_decide.execution.idempotency.Idempotent`, the call is released:
    the next attempt calls again (0.7.0). Any other exception leaves the outcome unknown.
    """


class OutcomeUnknown(ExecutionError):
    """An external call started and has no receipt: it may or may not have happened.

    Raised by :class:`~petri_decide.execution.idempotency.Idempotent` instead of calling
    again (0.7.0); the net takes ``on_failure``. Reconcile with the provider using the
    idempotency key given in the message.
    """


class ReceiptError(PetriDecideError):
    """A receipt store cannot be read or written (0.7.0)."""


class RunError(PetriDecideError):
    """The run cannot continue (failure without ``on_failure``, guard reached...)."""


class CheckpointError(PetriDecideError):
    """Checkpoint unreadable, incompatible with the configuration or not serializable."""


class AutoApprovalWarning(UserWarning):
    """A reviewer approves every review automatically (0.7.0).

    Emitted when the orchestrator is built with an ``approve_all`` reviewer (declared,
    or implicit for the ``default`` reviewer without policy), unless the configuration
    says it is a trial: ``{type: approve_all, trial_only: true}``. The Python API never
    refuses such a reviewer (``trial_only`` only silences this warning); the command line
    (``run``, ``resume``) refuses every automatic approval, ``trial_only`` included,
    without ``--allow-approve-all`` (0.8.0).
    """


class CheckpointIntegrityWarning(UserWarning):
    """A checkpoint is resumed while its integrity is not guaranteed (0.6.0, SecOps N3).

    Without audit key, the checkpoint ``mac`` is a plain SHA-256 that anyone able to
    write the store can recompute: it detects corruption, not an attacker. Also emitted
    when an unsigned 0.5.0 checkpoint is accepted with ``accept_unsigned=True``.
    """


class SupplyChainWarning(UserWarning):
    """A model is loaded without pinning (second round of 0.6.0, SecOps E3).

    GLiNER model without a 40-character commit ``revision`` (a new upload of the
    repository, or a moved branch or tag, changes it silently), or ONNX export whose
    ``gliner_onnx.py`` is executed without ``sha256`` check. Also logged, and listed by
    ``verify()``.
    With ``PETRI_DECIDE_STRICT_SUPPLY_CHAIN=1`` (0.6.0, round 3b) it is a
    :class:`ConfigError` instead.
    """


class RunLockedError(CheckpointError):
    """The run is already being executed (same ``run_id``, here or in another process).

    Nothing was executed. Wait for the other execution to finish; if it was interrupted,
    resume the run with ``resume``.
    """


class VerificationError(PetriDecideError):
    """The formal proof failed while ``require_verified`` is on.

    The full report is available in the :attr:`report` attribute.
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
EgressBlockedError = EgressBlocked
NotExecutedError = NotExecuted
OutcomeUnknownError = OutcomeUnknown
