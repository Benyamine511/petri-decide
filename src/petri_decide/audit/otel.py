"""Export of the events to OpenTelemetry (extra ``[otel]``).

Each event becomes a ``petri_decide.<kind>`` span whose attributes are the event's
fields (never raw data). Plug in the *tracer provider* of your choice (Jaeger, Tempo,
Datadog...) as usual with OTel.
"""

from __future__ import annotations

import importlib
from typing import Any

from .events import AuditEvent

__all__ = [
    "OtelObserver",
]


class OtelObserver:
    """Audit sink that emits one span per event.

    Args:
        tracer: OpenTelemetry tracer; default: ``opentelemetry.trace.get_tracer(name)``.
        name: name of the tracer created by default.
    """

    def __init__(self, tracer: Any = None, *, name: str = "petri_decide") -> None:
        if tracer is None:
            trace: Any = importlib.import_module("opentelemetry.trace")
            tracer = trace.get_tracer(name)
        self._tracer = tracer

    def emit(self, event: AuditEvent) -> None:
        """Create and end a span carrying the event's attributes."""
        attributes: dict[str, Any] = {}
        for key, value in event.to_dict().items():
            scalar = isinstance(value, bool | int | float | str)
            strings = isinstance(value, list) and all(isinstance(v, str) for v in value)
            if scalar or strings:
                attributes[f"petri_decide.{key}"] = value
        with self._tracer.start_as_current_span(f"petri_decide.{event.kind}") as span:
            span.set_attributes(attributes)
