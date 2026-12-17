"""State of a run, outcome of an execution and orchestrator counters (internal)."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from ..errors import EffectReviewRequired
from ..execution.task import Task
from ..net.model import Marking, Transition
from ..routing.gate import Decision

__all__ = ["STAT_NAMES", "Counters", "Execution", "RunState"]

STAT_NAMES = (
    "runs",
    "router_errors",
    "execution_failures",
    "hook_failures",
    "egress_blocked",
    "fatal_failures",
    "output_redacted",
    "output_review",
    "batch_pool_workers",
    "batch_pool_tasks",
    "batch_pool_waits",
    "batch_pool_wait_ms",
    "batch_pool_peak",
)


@dataclass
class RunState:
    """Complete state of a run in progress; this is what is saved as a checkpoint."""

    task: Task
    marking: Marking
    input_hash: str
    path: list[str] = field(default_factory=list)
    decisions: list[Decision] = field(default_factory=list)
    fires: int = 0
    calls: int = 0
    seq: int = 0
    seq_reserved: int = 0
    """Largest ``seq`` covered by the last checkpoint: never reused after resumption."""
    last_hash: str | None = None
    """``hash`` of the last emitted event (audit chaining)."""
    finished: bool = False
    final_state: str | None = None
    last_failure: str | None = None
    """Executor whose last execution failed with no success since (otherwise ``None``)."""
    generation: int = 0
    """Number of the last checkpoint written for this run (0: none yet, or a checkpoint
    written up to 0.8.1); increases by one at each save (ADR 0009)."""
    migrated_from: str | None = None
    """Format of the checkpoint this run was migrated from (``None``: not migrated)."""

    @property
    def run_id(self) -> str:
        return self.task.run_id

    def abandonment_warnings(self) -> tuple[str, ...]:
        """Abandonment warning after failure, if the last execution failed."""
        if not (self.finished and self.last_failure):
            return ()
        return (
            f"run finished in {self.final_state!r} although the last execution of "
            f"{self.last_failure} failed (abandonment after failure): no output replaces "
            "it, check result.errors",
        )


@dataclass(frozen=True)
class Execution:
    """Outcome of the execution of a batch representative, before validation in the net."""

    representative: Transition
    chosen: str
    output: Any = None
    failed: bool = False
    error_type: str | None = None
    error_message: str | None = None
    calls: int = 0
    latency_ms: float = 0.0
    approved: bool | None = None
    effects: tuple[dict[str, Any], ...] = ()
    """Journal of the external effects of the execution (ADR 0004), audited in order."""
    pause: EffectReviewRequired | None = None
    """Set when an effect awaits a human decision: the run pauses after this step."""


class Counters:
    """Thread-safe counters of an orchestrator (``Orchestrator.stats``)."""

    def __init__(self, names: tuple[str, ...] = STAT_NAMES) -> None:
        self._values = dict.fromkeys(names, 0)
        self._lock = threading.Lock()

    def count(self, name: str) -> None:
        with self._lock:
            self._values[name] += 1

    def add(self, name: str, amount: int) -> None:
        with self._lock:
            self._values[name] += amount

    def peak(self, name: str, value: int) -> None:
        """Keep the largest value seen (a gauge's maximum)."""
        with self._lock:
            self._values[name] = max(self._values[name], value)

    def snapshot(self) -> Mapping[str, int]:
        with self._lock:
            return MappingProxyType(dict(self._values))
