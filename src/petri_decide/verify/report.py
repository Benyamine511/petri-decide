"""Rapport de vérification : ce qui est prouvé, ce qui ne l'est pas, et pourquoi."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

# Types de violation.
DEADLOCK = "deadlock"
NON_TERMINATION = "non_termination"
BUDGET = "budget_conservation"
MAX_FIRES = "max_fires"
MAX_CALLS = "max_calls"
STATE_LIMIT = "state_limit"
STORE_CONFLICT = "store_conflict"


@dataclass(frozen=True)
class Violation:
    """Propriété violée, avec un chemin témoin (transitions tirées depuis l'état initial)."""

    kind: str
    message: str
    witness: tuple[str, ...] = ()


@dataclass(frozen=True)
class SmokeResult:
    """Résultat d'un exemple de contrôle d'un point de décision."""

    point: str
    text: str
    expected: str
    got: str
    ok: bool


@dataclass(frozen=True)
class VerificationReport:
    """Résultat de l'exploration exhaustive de l'espace d'états."""

    states: int
    violations: tuple[Violation, ...]
    warnings: tuple[str, ...]
    final_states: tuple[str, ...]
    max_fires_bound: int | None
    max_calls_bound: int | None
    smoke: tuple[SmokeResult, ...] = field(default=())

    @property
    def ok(self) -> bool:
        """Vrai si toutes les propriétés formelles sont prouvées."""
        return not self.violations

    @property
    def smoke_ok(self) -> bool:
        """Vrai si tous les exemples de contrôle partent sur la route attendue."""
        return all(result.ok for result in self.smoke)

    def summary(self) -> str:
        """Résumé lisible, en français."""
        lines = [
            f"Vérification : {'OK' if self.ok else 'ÉCHEC'} ({self.states} états explorés)",
        ]
        if self.ok:
            lines.append(
                "Prouvé : aucun blocage, terminaison de tous les runs, budgets conservés, "
                f"au plus {self.max_fires_bound} tir(s) et "
                f"{self.max_calls_bound} appel(s) d'exécutant."
            )
            lines.append(f"États finaux atteignables : {', '.join(self.final_states)}")
        for violation in self.violations:
            witness = " → ".join(violation.witness) if violation.witness else "(état initial)"
            lines.append(f"✗ {violation.kind} : {violation.message}\n    témoin : {witness}")
        lines.extend(f"⚠ {warning}" for warning in self.warnings)
        if self.smoke:
            failed = [r for r in self.smoke if not r.ok]
            lines.append(
                f"Exemples de contrôle : {len(self.smoke) - len(failed)}/{len(self.smoke)} OK"
            )
            lines.extend(
                f"✗ [{r.point}] attendu {r.expected}, obtenu {r.got} : {r.text!r}" for r in failed
            )
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        """Représentation JSON."""
        data = asdict(self)
        data["ok"] = self.ok
        data["smoke_ok"] = self.smoke_ok
        return data
