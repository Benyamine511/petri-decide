"""Export des événements vers OpenTelemetry (extra ``[otel]``).

Chaque événement devient un span ``petri_decide.<kind>`` dont les attributs sont
les champs de l'événement (jamais de données brutes). Branchez le *tracer
provider* de votre choix (Jaeger, Tempo, Datadog...) comme d'habitude avec OTel.
"""

from __future__ import annotations

import importlib
from typing import Any

from .events import AuditEvent


class OtelObserver:
    """Sink d'audit qui émet un span par événement.

    Args:
        tracer: tracer OpenTelemetry ; défaut : ``opentelemetry.trace.get_tracer(name)``.
        name: nom du tracer créé par défaut.
    """

    def __init__(self, tracer: Any = None, *, name: str = "petri_decide") -> None:
        if tracer is None:
            trace: Any = importlib.import_module("opentelemetry.trace")
            tracer = trace.get_tracer(name)
        self._tracer = tracer

    def emit(self, event: AuditEvent) -> None:
        """Crée et termine un span portant les attributs de l'événement."""
        attributes: dict[str, Any] = {}
        for key, value in event.to_dict().items():
            scalar = isinstance(value, bool | int | float | str)
            strings = isinstance(value, list) and all(isinstance(v, str) for v in value)
            if scalar or strings:
                attributes[f"petri_decide.{key}"] = value
        with self._tracer.start_as_current_span(f"petri_decide.{event.kind}") as span:
            span.set_attributes(attributes)
