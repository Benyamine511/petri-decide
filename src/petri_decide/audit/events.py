"""Événements d'audit.

Un événement ne contient **jamais** de texte de demande ni de sortie de modèle :
seulement des noms (transitions, labels), des scores, des raisons et des
empreintes (SHA-256, ou HMAC-SHA256 avec une clé d'audit). Les événements d'un run
sont chaînés (``prev_hash``, ``hash``) : voir :mod:`petri_decide.audit.chain`.
Le ``input_hash`` de la demande d'origine est répété dans chaque événement : on
relie ainsi toute la trace à la demande, même après un fan-in qui fait router un
autre contenu (``content_hash``).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Protocol, runtime_checkable

RUN_STARTED = "run_started"
RUN_RESUMED = "run_resumed"
DECISION = "decision"
FIRED = "fired"
EXECUTION_STARTED = "execution_started"
EXECUTION_FAILED = "execution_failed"
HUMAN_REVIEW = "human_review"
RUN_FINISHED = "run_finished"
HOOK_FAILED = "hook_failed"


@dataclass(frozen=True)
class AuditEvent:
    """Un événement de la trace d'un run."""

    run_id: str
    seq: int
    ts: float
    kind: str
    input_hash: str
    config_hash: str
    transition: str | None = None
    point: str | None = None
    label: str | None = None
    score: float | None = None
    reason: str | None = None
    flags: tuple[str, ...] = ()
    content_hash: str | None = None
    output_hash: str | None = None
    error_type: str | None = None
    error_hash: str | None = None
    latency_ms: float | None = None
    calls: int | None = None
    final_state: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    prev_hash: str | None = None
    """Empreinte (``hash``) de l'événement précédent du même run ; absente pour le premier."""
    hash: str | None = None
    """Empreinte de chaînage de cet événement (voir ``petri_decide.audit.chain``)."""

    def to_dict(self) -> dict[str, Any]:
        """Représentation JSON, sans les champs vides."""
        data = asdict(self)
        data["flags"] = list(self.flags)
        return {k: v for k, v in data.items() if v not in (None, [], {})}


@runtime_checkable
class AuditSink(Protocol):
    """Destination des événements d'audit (fichier, base, OpenTelemetry...)."""

    def emit(self, event: AuditEvent) -> None:
        """Enregistre un événement. Une exception interrompt le run (audit *fail-closed*)."""
        ...
