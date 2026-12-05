"""Verification report: what is proven, what is not, and why."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

__all__ = [
    "BUDGET",
    "DEADLOCK",
    "MAX_CALLS",
    "MAX_FIRES",
    "NON_TERMINATION",
    "STATE_LIMIT",
    "STORE_CONFLICT",
    "SUCCESS_UNCONFIRMED",
    "SmokeResult",
    "VerificationReport",
    "Violation",
]

# Types de violation.
DEADLOCK = "deadlock"
NON_TERMINATION = "non_termination"
BUDGET = "budget_conservation"
MAX_FIRES = "max_fires"
MAX_CALLS = "max_calls"
STATE_LIMIT = "state_limit"
STORE_CONFLICT = "store_conflict"
SUCCESS_UNCONFIRMED = "success_unconfirmed"


@dataclass(frozen=True)
class Violation:
    """Violated property, with a witness path (transitions fired from the initial state)."""

    kind: str
    message: str
    witness: tuple[str, ...] = ()


@dataclass(frozen=True)
class SmokeResult:
    """Result of a control example of a decision point."""

    point: str
    text: str
    expected: str
    got: str
    ok: bool


@dataclass(frozen=True)
class VerificationReport:
    """Result of the exhaustive exploration of the state space."""

    states: int
    violations: tuple[Violation, ...]
    warnings: tuple[str, ...]
    final_states: tuple[str, ...]
    max_fires_bound: int | None
    max_calls_bound: int | None
    smoke: tuple[SmokeResult, ...] = field(default=())
    success_states: tuple[str, ...] = ()
    """Success places (``net.success``) proven reached only after a confirming
    execution, with no failure since (0.7.0)."""

    @property
    def ok(self) -> bool:
        """True if all formal properties are proven."""
        return not self.violations

    @property
    def smoke_ok(self) -> bool:
        """True if all control examples go to the expected route."""
        return all(result.ok for result in self.smoke)

    def summary(self) -> str:
        """Readable summary."""
        lines = [
            f"Verification: {'OK' if self.ok else 'FAILED'} ({self.states} states explored)",
        ]
        if self.ok:
            lines.append(
                "Proven: no deadlock, termination of every run, budgets conserved, "
                f"at most {self.max_fires_bound} firing(s) and "
                f"{self.max_calls_bound} executor call(s)."
            )
            if self.success_states:
                lines.append(
                    "Proven: success state(s) reached only after a successful execution, "
                    f"never after a failure: {', '.join(self.success_states)}."
                )
            lines.append(f"Reachable final states: {', '.join(self.final_states)}")
        for violation in self.violations:
            witness = " → ".join(violation.witness) if violation.witness else "(initial state)"
            lines.append(f"✗ {violation.kind}: {violation.message}\n    witness: {witness}")
        lines.extend(f"⚠ {warning}" for warning in self.warnings)
        if self.smoke:
            failed = [r for r in self.smoke if not r.ok]
            lines.append(f"Control examples: {len(self.smoke) - len(failed)}/{len(self.smoke)} OK")
            lines.extend(
                f"✗ [{r.point}] expected {r.expected}, got {r.got}: {r.text!r}" for r in failed
            )
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        """JSON representation."""
        data = asdict(self)
        data["ok"] = self.ok
        data["smoke_ok"] = self.smoke_ok
        return data
