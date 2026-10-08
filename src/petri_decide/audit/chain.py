"""Chaînage des événements d'audit et vérification d'un fichier d'audit.

Chaque événement porte ``prev_hash`` (empreinte de l'événement précédent du même run,
absent pour le premier) et ``hash`` (empreinte de l'événement lui-même, calculée sur sa
représentation JSON canonique sans le champ ``hash``). Supprimer, modifier, réordonner ou
tronquer les événements d'un run casse la chaîne : :func:`verify_audit` le détecte.

* **Avec une clé d'audit** (variable ``PETRI_AUDIT_KEY`` par défaut, ou ``audit_key=``),
  les empreintes sont des HMAC-SHA256 (préfixe ``hmac-sha256:``) : sans la clé, personne
  ne peut recalculer une chaîne valide. Les empreintes de contenu (``input_hash``,
  ``content_hash``, ``output_hash``, ``error_hash``) sont elles aussi des HMAC : on ne
  peut plus retrouver une demande courte en essayant un dictionnaire de textes.
* **Sans clé** (défaut), le chaînage utilise SHA-256 (préfixe ``sha256:``) : il détecte
  les accidents et les retouches naïves, mais **pas** une personne capable de réécrire
  tout le fichier, qui peut recalculer toute la chaîne.

La clé n'apparaît jamais dans un événement, un message d'erreur, un ``repr`` ou la
provenance ; seules des sous-clés dérivées (HMAC de la clé) servent aux calculs.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ..errors import ConfigError
from ..execution.secrets import Secret
from .events import RUN_FINISHED, RUN_RESUMED, RUN_STARTED, AuditEvent
from .hashing import canonical_payload

DEFAULT_AUDIT_KEY_ENV = "PETRI_AUDIT_KEY"
"""Variable d'environnement lue par défaut pour la clé d'audit."""

MIN_KEY_LENGTH = 16
_PLAIN = "sha256:"
_KEYED = "hmac-sha256:"


def canonical_json(value: Any) -> str:
    """JSON canonique (clés triées, sans espaces) : base de toutes les empreintes."""
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=_default
    )


def _default(value: Any) -> Any:
    dump = getattr(value, "model_dump", None)  # objets Pydantic
    if callable(dump):
        return dump(mode="json")
    return repr(value)


def resolve_audit_key(
    key: str | Secret | None, key_env: str | None = DEFAULT_AUDIT_KEY_ENV
) -> Secret | None:
    """Clé fournie, sinon variable d'environnement ``key_env`` si elle est définie, sinon ``None``.

    Une clé trop courte est refusée avec un message qui ne contient pas sa valeur.

    Args:
        key: clé fournie (prioritaire).
        key_env: variable d'environnement lue sinon (``None`` : aucune).
    """
    if isinstance(key, Secret):
        secret: Secret | None = key
        origin = "audit_key"
    elif key:
        secret, origin = Secret(key), "audit_key"
    elif key_env and os.environ.get(key_env):
        secret, origin = Secret(os.environ[key_env]), key_env
    else:
        return None
    assert secret is not None
    if len(secret.reveal()) < MIN_KEY_LENGTH:
        raise ConfigError(
            f"clé d'audit trop courte ({origin}) : utilisez au moins {MIN_KEY_LENGTH} caractères "
            'aléatoires, par exemple la sortie de `python -c "import secrets; '
            'print(secrets.token_urlsafe(32))"`'
        )
    return secret


class AuditHasher:
    """Calcule les empreintes de l'audit : SHA-256 sans clé, HMAC-SHA256 avec clé.

    Args:
        key: clé d'audit ; ``None`` : SHA-256 simple.
    """

    __slots__ = ("_chain_key", "_content_key", "_key_id")

    def __init__(self, key: Secret | None = None) -> None:
        self._chain_key: bytes | None = None
        self._content_key: bytes | None = None
        self._key_id: str | None = None
        if key is not None:
            raw = key.reveal().encode("utf-8")
            # Sous-clés dérivées : la clé elle-même ne sert à aucun calcul exposé.
            self._chain_key = hmac.new(raw, b"petri-decide/chain", "sha256").digest()
            self._content_key = hmac.new(raw, b"petri-decide/content", "sha256").digest()
            self._key_id = hmac.new(raw, b"petri-decide/key-id", "sha256").hexdigest()[:16]

    @property
    def keyed(self) -> bool:
        """``True`` si une clé d'audit est utilisée (HMAC)."""
        return self._chain_key is not None

    @property
    def algorithm(self) -> str:
        """``"hmac-sha256"`` ou ``"sha256"``."""
        return "hmac-sha256" if self.keyed else "sha256"

    @property
    def key_id(self) -> str | None:
        """Identifiant non secret de la clé (pour refuser une reprise avec une autre clé)."""
        return self._key_id

    def __repr__(self) -> str:
        return f"AuditHasher({self.algorithm})"

    @staticmethod
    def _digest(key: bytes | None, payload: str) -> str:
        data = payload.encode("utf-8")
        if key is None:
            return _PLAIN + hashlib.sha256(data).hexdigest()
        return _KEYED + hmac.new(key, data, "sha256").hexdigest()

    def text(self, text: str) -> str:
        """Empreinte d'un texte (identique à ``sha256_text`` sans clé)."""
        return self._digest(self._content_key, text)

    def value(self, value: Any) -> str:
        """Empreinte d'une valeur (identique à ``stable_hash`` sans clé).

        Lève ``TypeError`` pour une valeur sans forme canonique (voir ``hashing``).
        """
        return self._digest(self._content_key, canonical_payload(value))

    def event_hash(self, event: Mapping[str, Any]) -> str:
        """Empreinte de chaînage d'un événement (représentation JSON, sans ``hash``)."""
        body = {k: v for k, v in event.items() if k != "hash"}
        return self._digest(self._chain_key, canonical_json(body))

    def seal(self, event: AuditEvent) -> AuditEvent:
        """Renvoie ``event`` complété de son ``hash``."""
        return replace(event, hash=self.event_hash(event.to_dict()))


# -- vérification --------------------------------------------------------------------


@dataclass(frozen=True)
class AuditVerification:
    """Résultat de :func:`verify_audit`."""

    ok: bool
    keyed: bool
    events: int
    runs: Mapping[str, str]
    """``{run_id: "terminé" | "incomplet"}``."""
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    interrupted: Mapping[str, int] = field(default_factory=dict)
    """Nombre d'événements de pas interrompus puis rejoués, par run."""
    file_mode: str = "inconnu"
    """Empreintes trouvées dans le fichier : ``"hmac-sha256"`` (signé), ``"sha256"``
    (chaîné sans signature), ``"mixte"`` ou ``"inconnu"``. ``keyed`` dit, lui, si la
    vérification disposait d'une clé."""
    key_missing: bool = False
    """Vrai si le fichier est signé mais qu'aucune clé n'a été fournie pour le vérifier."""

    def summary(self) -> str:
        """Résumé lisible (français) : état, contenu du fichier et clé utilisée ou non."""
        if self.ok:
            status = "INTÈGRE"
        elif self.key_missing and len(self.errors) == 1:
            status = "NON AUTHENTIFIÉ (clé absente)"
        else:
            status = "ALTÉRÉ OU INVALIDE"
        lines = [
            f"Audit {status} : {self.events} événement(s), {len(self.runs)} run(s) ; "
            + self._mode_text()
        ]
        lines += [f"  ✗ {e}" for e in self.errors]
        lines += [f"  ⚠ {w}" for w in self.warnings]
        return "\n".join(lines)

    def _mode_text(self) -> str:
        if self.file_mode == "hmac-sha256":
            if self.keyed:
                return "fichier signé HMAC-SHA256, vérifié avec clé"
            return "fichier signé HMAC-SHA256, signatures NON vérifiées (aucune clé fournie)"
        if self.file_mode == "sha256":
            if self.keyed:
                return "fichier chaîné SHA-256 sans signature, alors qu'une clé est fournie"
            return "fichier chaîné SHA-256 sans signature, vérifié sans clé"
        if self.file_mode == "mixte":
            return "empreintes mixtes HMAC-SHA256 / SHA-256 (fichier incohérent)"
        return "aucune empreinte reconnue"

    def to_dict(self) -> dict[str, Any]:
        """Représentation JSON."""
        return {
            "ok": self.ok,
            "keyed": self.keyed,
            "events": self.events,
            "runs": dict(self.runs),
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "interrupted": dict(self.interrupted),
            "file_mode": self.file_mode,
            "key_missing": self.key_missing,
        }


_UNKEYED_WARNING = (
    "chaînage SHA-256 sans clé : détecte les altérations accidentelles ou partielles, mais "
    "pas une réécriture complète du fichier par quelqu'un qui recalcule la chaîne ; "
    f"définissez {DEFAULT_AUDIT_KEY_ENV} pour des empreintes HMAC"
)
_LIMITS_WARNING = (
    "la suppression d'un run entier n'est pas détectable dans un fichier (chaînage par run) : "
    "comparez la liste des runs à votre source de vérité si besoin"
)


@dataclass
class _RunTrack:
    seen: dict[str, int] = field(default_factory=dict)  # hash -> seq
    last_hash: str | None = None
    last_seq: int = 0
    last_kind: str = ""
    input_hash: str | None = None
    interrupted: int = 0


def _iter_source(
    source: str | Path | Iterable[AuditEvent | Mapping[str, Any]],
    errors: list[str],
) -> Iterable[tuple[str, dict[str, Any]]]:
    if isinstance(source, str | Path):
        path = Path(source)
        with path.open(encoding="utf-8") as handle:
            for number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    errors.append(f"ligne {number} : JSON invalide (ligne tronquée ou modifiée)")
                    continue
                if not isinstance(data, dict):
                    errors.append(f"ligne {number} : un objet JSON est attendu")
                    continue
                yield f"ligne {number}", data
        return
    for number, item in enumerate(source, start=1):
        data = item.to_dict() if isinstance(item, AuditEvent) else dict(item)
        yield f"événement {number}", data


def verify_audit(
    source: str | Path | Iterable[AuditEvent | Mapping[str, Any]],
    *,
    key: str | Secret | None = None,
    key_env: str | None = DEFAULT_AUDIT_KEY_ENV,
    allow_incomplete: bool = False,
) -> AuditVerification:
    """Vérifie l'intégrité d'un audit : fichier JSON Lines ou suite d'événements.

    Par run (les runs peuvent être entrelacés) : chaque événement doit avoir une
    empreinte exacte, ``prev_hash`` doit désigner l'événement précédent, les ``seq``
    doivent se suivre (un saut n'est admis que juste avant ``run_resumed``), le premier
    événement est ``run_started`` et, sauf ``allow_incomplete=True``, le dernier est
    ``run_finished``. ``run_resumed`` peut se rattacher à un événement antérieur (dernier
    checkpoint) : les événements du pas interrompu sont alors signalés en avertissement.

    La clé est ``key``, sinon la variable ``key_env`` (``PETRI_AUDIT_KEY``) si elle est
    définie. Avec une clé, un événement non signé (``sha256:``) est une erreur
    (rétrogradation). Sans clé, un fichier signé ne peut pas être authentifié (erreur).

    Args:
        source: chemin d'un fichier JSON Lines, ou suite d'événements (``AuditEvent`` ou ``dict``).
        key: clé d'audit (``str`` ou :class:`Secret`).
        key_env: variable lue si ``key`` est absente (``None`` : jamais).
        allow_incomplete: accepte un run sans ``run_finished`` (en cours ou interrompu).

    Example:
        >>> import petri_decide
        >>> from petri_decide import MemoryAuditSink, verify_audit
        >>> sink = MemoryAuditSink()
        >>> workflow = petri_decide.load(
        ...     petri_decide.example_config(), audit=sink, audit_key_env=None
        ... )
        >>> _ = workflow.run("Résume ce paragraphe.")
        >>> verify_audit(sink.events, key_env=None).ok
        True
    """
    secret = resolve_audit_key(key, key_env)
    state = _AuditCheck(AuditHasher(secret), key_env)
    for where, data in _iter_source(source, state.errors):
        state.check_event(where, data)
    return state.result(allow_incomplete)


@dataclass
class _AuditCheck:
    """State of one :func:`verify_audit` pass: per-run tracks, counters, findings."""

    hasher: AuditHasher
    key_env: str | None
    plain: AuditHasher = field(default_factory=AuditHasher)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    tracks: dict[str, _RunTrack] = field(default_factory=dict)
    count: int = 0
    missing_key_reported: bool = False
    signed_events: int = 0
    plain_events: int = 0

    def check_event(self, where: str, data: Mapping[str, Any]) -> None:
        """Checks one event: fields, hash, then order and links within its run."""
        self.count += 1
        run_id = data.get("run_id")
        seq = data.get("seq")
        kind = data.get("kind")
        if not isinstance(run_id, str) or not isinstance(seq, int) or not isinstance(kind, str):
            self.errors.append(f"{where} : champs run_id, seq ou kind absents ou invalides")
            return
        label = f"{where} (run {run_id!r}, seq {seq})"
        track = self.tracks.setdefault(run_id, _RunTrack())
        claimed = data.get("hash")
        if not isinstance(claimed, str):
            self.errors.append(
                f"{label} : événement non chaîné (pas de hash ; audit antérieur à 0.4.0 ?)"
            )
            return
        self._check_hash(label, claimed, data)
        self._check_links(label, track, claimed, data.get("prev_hash"), seq, kind)
        input_hash = data.get("input_hash")
        if track.input_hash is None:
            track.input_hash = input_hash
        elif input_hash != track.input_hash:
            self.errors.append(f"{label} : input_hash différent du reste du run")
        track.seen[claimed] = seq
        track.last_hash = claimed
        track.last_seq = max(track.last_seq, seq)
        track.last_kind = kind

    def _check_hash(self, label: str, claimed: str, data: Mapping[str, Any]) -> None:
        """1. The event hash: signed (HMAC) or plain (SHA-256), and consistent with the key."""
        if claimed.startswith(_KEYED):
            self.signed_events += 1
            if not self.hasher.keyed:
                if not self.missing_key_reported:
                    self.errors.append(
                        f"audit signé HMAC mais aucune clé fournie : définissez "
                        f"{self.key_env or DEFAULT_AUDIT_KEY_ENV} (ou --key-env) pour "
                        "l'authentifier"
                    )
                    self.missing_key_reported = True
            elif not hmac.compare_digest(claimed, self.hasher.event_hash(data)):
                self.errors.append(f"{label} : signature invalide (événement modifié ou autre clé)")
        elif claimed.startswith(_PLAIN):
            self.plain_events += 1
            if self.hasher.keyed:
                self.errors.append(
                    f"{label} : événement non signé alors qu'une clé est fournie (rétrogradation ?)"
                )
            elif not hmac.compare_digest(claimed, self.plain.event_hash(data)):
                self.errors.append(f"{label} : empreinte invalide (événement modifié)")
        else:
            self.errors.append(f"{label} : format d'empreinte inconnu")

    def _check_links(
        self, label: str, track: _RunTrack, claimed: str, prev: Any, seq: int, kind: str
    ) -> None:
        """2. Order, continuity and links with the previous event of the same run."""
        first = not track.seen and track.last_seq == 0
        if claimed in track.seen:
            self.errors.append(f"{label} : événement dupliqué")
        if first:
            self._check_first(label, prev, seq, kind)
        elif seq <= track.last_seq:
            self.errors.append(f"{label} : ordre invalide (seq précédent {track.last_seq})")
        elif kind == RUN_RESUMED:
            self._check_resumed(label, track, prev)
        else:
            if seq != track.last_seq + 1:
                self.errors.append(
                    f"{label} : seq attendu {track.last_seq + 1} (événement(s) supprimé(s) ?)"
                )
            if prev != track.last_hash:
                self.errors.append(f"{label} : prev_hash ne correspond pas à l'événement précédent")

    def _check_first(self, label: str, prev: Any, seq: int, kind: str) -> None:
        if kind == RUN_STARTED:
            if seq != 1 or prev is not None:
                self.errors.append(
                    f"{label} : run_started doit ouvrir la chaîne (seq 1, sans prev)"
                )
        elif not (kind == RUN_RESUMED and prev is None):
            self.errors.append(f"{label} : début du run manquant (run_started supprimé ?)")

    def _check_resumed(self, label: str, track: _RunTrack, prev: Any) -> None:
        if prev is not None and prev not in track.seen:
            self.errors.append(f"{label} : run_resumed rattaché à un événement inconnu")
        elif prev != track.last_hash:
            # Resumed from an earlier checkpoint: the interrupted step is replayed.
            anchor = -1 if prev is None else track.seen[prev]
            track.interrupted += sum(1 for s in track.seen.values() if s > anchor)

    def _summarize_runs(self, allow_incomplete: bool) -> tuple[dict[str, str], dict[str, int]]:
        runs: dict[str, str] = {}
        interrupted: dict[str, int] = {}
        for run_id, track in self.tracks.items():
            done = track.last_kind == RUN_FINISHED
            runs[run_id] = "terminé" if done else "incomplet"
            if track.interrupted:
                interrupted[run_id] = track.interrupted
                self.warnings.append(
                    f"run {run_id!r} : {track.interrupted} événement(s) d'un pas interrompu puis "
                    "rejoué à la reprise (leur fin éventuelle n'est pas vérifiable)"
                )
            if not done:
                message = f"run {run_id!r} incomplet (dernier événement : {track.last_kind or '-'})"
                if allow_incomplete:
                    self.warnings.append(message)
                else:
                    self.errors.append(message + " : fichier tronqué ou run en cours/interrompu")
        return runs, interrupted

    def _file_mode(self) -> str:
        if self.signed_events and self.plain_events:
            return "mixte"
        if self.signed_events:
            return "hmac-sha256"
        if self.plain_events:
            return "sha256"
        return "inconnu"

    def result(self, allow_incomplete: bool) -> AuditVerification:
        """Final checks (complete runs, warnings) and the verification result."""
        runs, interrupted = self._summarize_runs(allow_incomplete)
        if self.count == 0:
            self.errors.append("aucun événement")
        if not self.hasher.keyed and self.plain_events:
            # Only for files really chained without a key (a signed file checked without a
            # key is already an explicit error).
            self.warnings.append(_UNKEYED_WARNING)
        self.warnings.append(_LIMITS_WARNING)
        return AuditVerification(
            ok=not self.errors,
            keyed=self.hasher.keyed,
            events=self.count,
            runs=runs,
            errors=tuple(self.errors),
            warnings=tuple(self.warnings),
            interrupted=interrupted,
            file_mode=self._file_mode(),
            key_missing=self.missing_key_reported,
        )
