"""Public exceptions of petri-decide.

All derive from :class:`PetriDecideError`: a single ``except`` catches them all. Messages
never contain raw business data (request texts, model outputs), only names and
configuration paths, so they can be logged safely.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

__all__ = [
    "AuditUnreadableError",
    "AutoApprovalWarning",
    "BudgetExceeded",
    "BudgetExceededError",
    "CheckpointError",
    "CheckpointIntegrityWarning",
    "ConfigError",
    "ContractViolation",
    "ContractViolationError",
    "EffectConflictError",
    "EffectRejected",
    "EffectRejectedError",
    "EffectReviewRequired",
    "EffectReviewRequiredError",
    "EffectTransitionError",
    "EgressBlocked",
    "EgressBlockedError",
    "ExecutionError",
    "FencedOffError",
    "LeaseLostError",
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
    "StaleCheckpointError",
    "StrictProfileError",
    "SupplyChainWarning",
    "VerificationError",
]

if TYPE_CHECKING:
    from .verify.report import VerificationReport


class PetriDecideError(Exception):
    """Root of all the framework's errors."""


class ConfigError(PetriDecideError):
    """Invalid configuration. The message gives the path of the faulty key."""


class StrictProfileError(ConfigError):
    """The ``production-strict`` profile refuses to start (ADR 0006).

    The message lists every failing check, by name, with what to change. A check can only
    be relaxed by a named exception with its justification
    (``strict_exceptions: {check: justification}``), recorded in the provenance and the
    audit. :attr:`findings` holds the failing checks (``code``, ``message``).
    """

    def __init__(self, findings: Sequence[Any]) -> None:
        self.findings = tuple(findings)
        lines = "\n".join(f"  - {finding}" for finding in self.findings)
        super().__init__(
            f"production-strict profile: {len(self.findings)} check(s) failed:\n{lines}\n"
            "Fix each point; only if it is justified, declare a named exception: "
            'strict_exceptions: {<check>: "<justification>"} (recorded in the provenance '
            "and the audit)"
        )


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


class EffectRejected(NotExecuted):
    """Raised by an executor: the remote side refused the effect for good; nothing happened.

    Behind :class:`~petri_decide.execution.idempotency.Idempotent` with an effect store
    (ADR 0004), the effect is recorded ``failed_permanent`` and never sent again with
    this key; the net takes ``on_failure``. With a receipt store it behaves like
    :class:`NotExecuted` (the receipt is released).
    """


class EffectTransitionError(ReceiptError):
    """An effect record was asked to move along a transition its state machine forbids.

    The message names the key and the two states, never the stored value (ADR 0004).
    """


class EffectConflictError(ReceiptError):
    """An effect record changed between its read and its write (compare-and-set lost).

    Another writer (a concurrent worker, a human resolution) moved the record first;
    nothing was written. Read the record again before deciding.
    """


class RunError(PetriDecideError):
    """The run cannot continue (failure without ``on_failure``, guard reached...)."""


class EffectReviewRequired(RunError):
    """The run is paused: an external effect has an unknown outcome and awaits a human.

    Raised out of ``run`` and ``resume`` (ADR 0004) when an effect could not be
    reconciled: its record is ``escalated`` in the effect store, the checkpoint is left
    unfinished and nothing is sent again. Resolve it (``petri-decide effects resolve``
    or :class:`~petri_decide.effects.ReviewQueue`), then resume the run.

    Attributes:
        keys: idempotency keys of the escalated effects.
    """

    def __init__(self, message: str, keys: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.keys = tuple(keys)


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


class LeaseLostError(CheckpointError):
    """The worker's lease on a run is lost: it stopped before its next write or effect.

    Raised by a run coordinator (ADR 0003) when a lease expired, was released or could
    not be renewed, and by the orchestrator at its next audit event, executor or
    reviewer call or checkpoint after that. Nothing more was written by this worker.
    Another worker may own the run now: resume it there, or resume it again here once
    the lease has expired.
    """


class FencedOffError(LeaseLostError):
    """A write was refused because its lease is not the current one of the run.

    A newer lease (higher fencing token) took the run over, the lease was forged, or
    the checkpoint generation written is not newer than the last one written for the
    run. The message names the run, the tokens and generations, never any content.
    """


class StaleCheckpointError(CheckpointError):
    """The checkpoint of a run is older than the last one written for this run.

    A signed checkpoint proves who wrote it, not that it is the latest one: the store
    keeps a freshness record (last generation written, run finished or not) and
    resumption refuses an earlier checkpoint, or a checkpoint whose record is missing
    (ADR 0009). Restore the latest checkpoint, or restart the work under a new
    ``run_id``.
    """


class AuditUnreadableError(CheckpointError):
    """The audit of a run cannot be read at resumption or migration: nothing is resumed.

    The audit file cannot be opened or read, a line about the run is not valid UTF-8,
    or a line that may concern the run is longer than
    :data:`petri_decide.audit.history.MAX_AUDIT_LINE_BYTES`. The message names the
    file (or table) and the line number, never its content. Make the audit readable
    again; the checkpoint is left as it was.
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
EffectRejectedError = EffectRejected
EffectReviewRequiredError = EffectReviewRequired
