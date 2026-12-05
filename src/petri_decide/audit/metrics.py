"""Metrics aggregated from the audit events (0.7.0).

:class:`MetricsSink` is an audit sink like the others: add it to ``audit=`` (next to a
file or OpenTelemetry) and read :meth:`MetricsSink.snapshot` or
:meth:`MetricsSink.prometheus`. It keeps counts and histograms only, keyed by names of
the configuration (transitions, points, reasons, flags, error types, final states):
never a request text, an output or a run identifier beyond the runs in flight.

Measured per transition: executions, failures by error type, latency (histogram), fires;
per decision point: decisions, routed automatically, fallbacks (every reason other than
``confident`` and ``conformal_singleton``), count per reason; flags raised by the
detectors (``pii``, ``secret``...); retries (an execution started again in the same run,
replays after a resumption excluded); runs started, resumed, finished per final state,
with their latency (from ``run_started`` or ``run_resumed`` to ``run_finished``).
"""

from __future__ import annotations

import bisect
import threading
from collections import OrderedDict
from collections.abc import Mapping
from typing import Any

from .events import (
    DECISION,
    EXECUTION_FAILED,
    EXECUTION_STARTED,
    FIRED,
    RUN_FINISHED,
    RUN_RESUMED,
    RUN_STARTED,
    AuditEvent,
)

__all__ = ["BUCKETS_MS", "MetricsSink"]

BUCKETS_MS = (1, 5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 30000, 60000)
"""Upper bounds (ms) of the latency histograms; the last bucket is ``+Inf``."""

_ROUTED = frozenset({"confident", "conformal_singleton"})


class _Histogram:
    def __init__(self) -> None:
        self.counts = [0] * (len(BUCKETS_MS) + 1)
        self.count = 0
        self.total = 0.0
        self.max = 0.0

    def observe(self, value: float) -> None:
        self.counts[bisect.bisect_left(BUCKETS_MS, value)] += 1
        self.count += 1
        self.total += value
        self.max = max(self.max, value)

    def quantile(self, q: float) -> float:
        """Upper bound of the bucket holding the quantile (``max`` for the last one)."""
        if not self.count:
            return 0.0
        rank, seen = q * self.count, 0
        for index, count in enumerate(self.counts):
            seen += count
            if seen >= rank and count:
                return float(BUCKETS_MS[index]) if index < len(BUCKETS_MS) else self.max
        return self.max

    def to_dict(self) -> dict[str, Any]:
        cumulative, buckets = 0, {}
        for bound, count in zip((*BUCKETS_MS, "+Inf"), self.counts, strict=True):
            cumulative += count
            buckets[str(bound)] = cumulative
        return {"count": self.count, "sum": self.total, "max": self.max, "buckets": buckets}


class _Transition:
    def __init__(self) -> None:
        self.executions = 0
        self.failures = 0
        self.fires = 0
        self.errors: dict[str, int] = {}
        self.latency = _Histogram()


class MetricsSink:
    """Audit sink that aggregates the events into metrics (see the module docstring).

    Thread-safe; :meth:`emit` never raises on an unexpected event.

    Args:
        max_in_flight: runs followed at once for the run latency and the retries; beyond,
            the oldest is dropped (a run interrupted by a crash never finishes).
    """

    def __init__(self, *, max_in_flight: int = 10_000) -> None:
        self._lock = threading.Lock()
        self._max_in_flight = max(1, max_in_flight)
        self._in_flight: OrderedDict[str, tuple[float, dict[str, int]]] = OrderedDict()
        self._transitions: dict[str, _Transition] = {}
        self._points: dict[str, dict[str, Any]] = {}
        self._flags: dict[str, int] = {}
        self._final_states: dict[str, int] = {}
        self._run_latency = _Histogram()
        self._started = self._resumed = self._retries = 0

    def _transition(self, name: str | None) -> _Transition:
        return self._transitions.setdefault(name or "?", _Transition())

    def _follow(self, event: AuditEvent) -> None:
        self._in_flight[event.run_id] = (event.ts, {})
        self._in_flight.move_to_end(event.run_id)
        while len(self._in_flight) > self._max_in_flight:
            self._in_flight.popitem(last=False)

    def _execution_started(self, event: AuditEvent) -> None:
        self._transition(event.transition).executions += 1
        followed = self._in_flight.get(event.run_id)
        if followed is not None and event.transition is not None:
            seen = followed[1]
            if seen.get(event.transition):
                self._retries += 1
            seen[event.transition] = seen.get(event.transition, 0) + 1

    def _decision(self, event: AuditEvent) -> None:
        point = self._points.setdefault(
            event.point or "?", {"decisions": 0, "routed": 0, "fallback": 0, "reasons": {}}
        )
        point["decisions"] += 1
        point["routed" if (event.reason or "") in _ROUTED else "fallback"] += 1
        for reason in (event.reason or "?").split("+"):
            point["reasons"][reason] = point["reasons"].get(reason, 0) + 1

    def _finished(self, event: AuditEvent) -> None:
        state = event.final_state or "?"
        self._final_states[state] = self._final_states.get(state, 0) + 1
        followed = self._in_flight.pop(event.run_id, None)
        if followed is not None:
            self._run_latency.observe((event.ts - followed[0]) * 1000)

    def emit(self, event: AuditEvent) -> None:
        """Aggregate one event."""
        with self._lock:
            for flag in event.flags:
                self._flags[flag] = self._flags.get(flag, 0) + 1
            kind = event.kind
            if kind == RUN_STARTED:
                self._started += 1
                self._follow(event)
            elif kind == RUN_RESUMED:
                self._resumed += 1
                self._follow(event)  # replays after a resumption are not retries
            elif kind == EXECUTION_STARTED:
                self._execution_started(event)
            elif kind == DECISION:
                self._decision(event)
            elif kind in (FIRED, EXECUTION_FAILED):
                transition = self._transition(event.transition)
                if kind == FIRED:
                    transition.fires += 1
                else:
                    transition.failures += 1
                    error = event.error_type or "?"
                    transition.errors[error] = transition.errors.get(error, 0) + 1
                if event.latency_ms is not None:
                    transition.latency.observe(event.latency_ms)
            elif kind == RUN_FINISHED:
                self._finished(event)

    def quantile(self, transition: str, q: float) -> float:
        """Latency quantile (ms) of a transition: upper bound of its histogram bucket."""
        with self._lock:
            found = self._transitions.get(transition)
            return found.latency.quantile(q) if found is not None else 0.0

    def snapshot(self) -> dict[str, Any]:
        """Current metrics (copies)."""
        with self._lock:
            return {
                "transitions": {
                    name: {
                        "executions": t.executions,
                        "fires": t.fires,
                        "failures": t.failures,
                        "errors": dict(t.errors),
                        "latency_ms": t.latency.to_dict(),
                    }
                    for name, t in sorted(self._transitions.items())
                },
                "points": {
                    name: {**p, "reasons": dict(p["reasons"])} for name, p in self._points.items()
                },
                "flags": dict(self._flags),
                "retries": self._retries,
                "runs": {
                    "started": self._started,
                    "resumed": self._resumed,
                    "finished": sum(self._final_states.values()),
                    "in_flight": len(self._in_flight),
                    "final_states": dict(self._final_states),
                    "latency_ms": self._run_latency.to_dict(),
                },
            }

    def prometheus(self, prefix: str = "petri_decide") -> str:
        """Metrics in the Prometheus text format (to serve on ``/metrics``)."""
        snap = self.snapshot()
        lines: list[str] = []

        def add(name: str, labels: Mapping[str, str], value: float) -> None:
            text = ",".join(f'{k}="{_escape(v)}"' for k, v in labels.items())
            lines.append(
                f"{prefix}_{name}{{{text}}} {value:g}" if text else f"{prefix}_{name} {value:g}"
            )

        for name, t in snap["transitions"].items():
            add("executions_total", {"transition": name}, t["executions"])
            add("fires_total", {"transition": name}, t["fires"])
            for error, count in t["errors"].items():
                add("execution_failures_total", {"transition": name, "error": error}, count)
            for bound, count in t["latency_ms"]["buckets"].items():
                add("execution_latency_ms_bucket", {"transition": name, "le": bound}, count)
            add("execution_latency_ms_sum", {"transition": name}, t["latency_ms"]["sum"])
            add("execution_latency_ms_count", {"transition": name}, t["latency_ms"]["count"])
        for name, p in snap["points"].items():
            for reason, count in p["reasons"].items():
                add("decisions_total", {"point": name, "reason": reason}, count)
            add("fallbacks_total", {"point": name}, p["fallback"])
        for flag, count in snap["flags"].items():
            add("flags_total", {"flag": flag}, count)
        add("retries_total", {}, snap["retries"])
        runs = snap["runs"]
        add("runs_started_total", {}, runs["started"])
        add("runs_resumed_total", {}, runs["resumed"])
        add("runs_in_flight", {}, runs["in_flight"])
        for state, count in runs["final_states"].items():
            add("runs_finished_total", {"final_state": state}, count)
        return "\n".join(lines) + "\n"


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
