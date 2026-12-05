"""Output guard (0.7.0): what an executor produces is inspected before it is kept.

The egress guard checks what is about to be **sent** to a model; the output guard checks
what an executor **returns**, before it becomes ``task.output``, ``task.outputs``, a
``store`` key of ``task.data`` (read by the next steps), the run's result and the
checkpoint. It runs on every executor, local code and remote models alike: a database
lookup can return personal data as easily as a model.

The output is read in full, recursively, as the egress guard reads data (texts,
mappings, lists, sets, dataclasses, Pydantic models, NumPy arrays, the attributes of any
object); what cannot be read in full (an iterator, an object without readable state,
nesting deeper than 32 levels) raises the flag ``uninspectable``. The detectors are those
of ``output_guard.detectors`` (default ``pii`` and ``secret``). Policies:

* ``block``: the execution fails (``on_failure``) with a message naming the flags only;
  the output is not kept anywhere;
* ``redact``: each flagged value (a text, a number read as a phone, a key) is replaced by
  ``[redacted]``, the structure is kept (objects become mappings); a value still flagged
  once redacted, or that cannot be inspected, blocks;
* ``review``: the transition fires its business outcome ``review_outcome`` (declared in
  its ``outcomes``, so ``verify`` proves the branch); the output is kept for the reviewer;
* ``allow``: no inspection.

``output_schema`` validates the output (a Pydantic model, or a callable returning
``False`` or raising to refuse); the error names the fields, never their values. When a
guard is active, an error message that holds personal data or a secret is withheld from
``task.errors`` (and so from the result, the checkpoints and the failure summary given
to the next attempt).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from ..errors import ExecutionError
from ..net.model import Transition
from ..routing.detectors import Detector
from .egress import (
    UNINSPECTABLE,
    EgressGuard,
    Uninspectable,
    _number_as_phone,
    _plain,
    serialize_data,
)

__all__ = ["REDACTED", "OutputGuard", "schema_validator"]

REDACTED = "[redacted]"

Validator = Callable[[Any], None]


class OutputGuard:
    """Inspect, redact or refuse executor outputs (see the module).

    Args:
        detectors: ``{name: detector}`` run on the outputs (fail-closed).
        policy: default policy (``allow``, ``redact``, ``block``, ``review``).
        review_outcome: business outcome fired by the ``review`` policy.
        schemas: ``{transition: validator}`` (see :func:`schema_validator`).
    """

    def __init__(
        self,
        detectors: Mapping[str, Detector],
        *,
        policy: str = "allow",
        review_outcome: str = "review",
        schemas: Mapping[str, Validator] | None = None,
    ) -> None:
        self._detect = EgressGuard(detectors)
        self.policy = policy
        self.review_outcome = review_outcome
        self.schemas = dict(schemas or {})

    @property
    def detectors(self) -> tuple[str, ...]:
        """Names of the detectors run on the outputs."""
        return tuple(self._detect.detectors)

    def policy_for(self, transition: Transition) -> str:
        """Policy of ``transition``: its own ``output_policy``, otherwise the default."""
        return transition.output_policy or self.policy

    def flags(self, value: Any) -> tuple[str, ...]:
        """Flags raised on ``value`` read in full; ``uninspectable`` if it cannot be."""
        try:
            text = serialize_data({"output": value})
        except Uninspectable:
            return (UNINSPECTABLE,)
        return self._detect(text)

    def apply(self, transition: Transition, chosen: str, output: Any) -> tuple[str, Any, str]:
        """``(transition to fire, output to keep, action)`` for an execution's output.

        ``action`` is ``"kept"``, ``"redacted"`` or ``"review"``; a refused output raises
        :class:`~petri_decide.errors.ExecutionError` (``on_failure``).
        """
        validator = self.schemas.get(transition.name)
        if validator is not None:
            validator(output)
        policy = self.policy_for(transition)
        if policy == "allow":
            return chosen, output, "kept"
        flags = self.flags(output)
        if not flags:
            return chosen, output, "kept"
        if policy == "redact" and UNINSPECTABLE not in flags:
            redacted = self._redact(_plain(output, 0, set()))
            if not self.flags(redacted):
                return chosen, redacted, "redacted"
        if policy == "review":
            return transition.outcomes[self.review_outcome], output, "review"
        raise ExecutionError(
            f"output guard: flag(s) {list(flags)} in the output of {transition.name}: not stored"
        )

    def message(self, text: str) -> str:
        """``text``, or a placeholder naming the flags when it holds sensitive content."""
        flags = self._detect(text)
        return f"[message withheld by the output guard: {', '.join(flags)}]" if flags else text

    def _redact(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {
                (REDACTED if self._detect(key) else key): self._redact(item)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [self._redact(item) for item in value]
        if isinstance(value, str):
            return REDACTED if self._detect(value) else value
        phone = _number_as_phone(value)
        if phone and self._detect(phone):
            return REDACTED
        return value


def schema_validator(name: str, schema: Any) -> Validator:
    """Validator of ``output_schema`` ``name``: a Pydantic model or a callable.

    The error names the failing fields, never their values (they may be sensitive).
    """
    validate = getattr(schema, "model_validate", None)
    if callable(validate):

        def check_model(output: Any) -> None:
            if isinstance(output, schema):
                return
            try:
                validate(output)
            except Exception as exc:  # noqa: BLE001 (a pydantic ValidationError, or a bad type)
                errors = getattr(exc, "errors", None)
                fields = (
                    sorted({".".join(str(p) for p in e.get("loc", ())) for e in errors()})
                    if callable(errors)
                    else []
                )
                raise ExecutionError(
                    f"output does not match {name}: invalid field(s) {fields}"
                ) from None

        return check_model
    if not callable(schema):
        raise TypeError(f"output_schema {name}: a Pydantic model or a callable is expected")

    def check_callable(output: Any) -> None:
        try:
            accepted = schema(output)
        except Exception as exc:  # noqa: BLE001 (the validator refuses: its message may hold values)
            raise ExecutionError(f"output rejected by {name} ({type(exc).__name__})") from None
        if accepted is False:
            raise ExecutionError(f"output rejected by {name}")

    return check_callable
