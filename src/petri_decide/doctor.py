"""Diagnostic de l'installation et d'un workflow (``petri-decide doctor``).

Aucun appel réseau ni requête LLM : le diagnostic lit l'environnement (version de
Python, extras installés, variables de clés **présentes ou non**, jamais leur valeur),
charge et vérifie le workflow, et contrôle l'accès aux modèles GLiNER (fichiers d'export,
cache local ; chargement réel seulement avec ``load_models=True``).
"""

from __future__ import annotations

import importlib.util
import os
import sys
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from ._version import __version__
from .audit.chain import DEFAULT_AUDIT_KEY_ENV, MIN_KEY_LENGTH
from .errors import PetriDecideError

Status = Literal["ok", "info", "warn", "error"]

MIN_PYTHON = (3, 11)

# extra → (modules requis, usage)
EXTRAS: Mapping[str, tuple[tuple[str, ...], str]] = {
    "pydantic": (("pydantic",), "sorties typées (output_type)"),
    "pydantic-ai": (("pydantic_ai", "openai"), "exécutant type: pydantic-ai"),
    "gliner": (("gliner2", "torch", "transformers"), "routeur type: gliner"),
    "onnx": (("onnxruntime", "tokenizers", "numpy"), "routeur type: gliner-onnx"),
    "otel": (("opentelemetry",), "traces OpenTelemetry"),
}
_ROUTER_EXTRAS = {"gliner": "gliner", "gliner-onnx": "onnx"}
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


@dataclass(frozen=True)
class Check:
    """Un contrôle : ``status`` vaut ``ok``, ``info``, ``warn`` ou ``error``."""

    name: str
    status: Status
    message: str


@dataclass
class DoctorReport:
    """Résultat de :func:`diagnose` ; ``ok`` est faux dès qu'un contrôle est en erreur."""

    version: str = __version__
    config: str | None = None
    checks: list[Check] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """Vrai si aucun contrôle n'est en erreur (les avertissements n'y changent rien)."""
        return not any(c.status == "error" for c in self.checks)

    def count(self, status: Status) -> int:
        """Nombre de contrôles qui ont ce statut (``"ok"``, ``"warn"``, ``"error"``…)."""
        return sum(1 for c in self.checks if c.status == status)

    def add(self, name: str, status: Status, message: str) -> None:
        """Ajoute le résultat d'un contrôle."""
        self.checks.append(Check(name, status, message))

    def to_dict(self) -> dict[str, Any]:
        """Représentation JSON (sortie de ``petri-decide doctor --json``)."""
        return {
            "version": self.version,
            "config": self.config,
            "ok": self.ok,
            "errors": self.count("error"),
            "warnings": self.count("warn"),
            "checks": [asdict(c) for c in self.checks],
        }


def _installed(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def _missing_modules(extra: str) -> list[str]:
    return [m for m in EXTRAS[extra][0] if not _installed(m)]


def diagnose(
    config: str | Path | None = None,
    *,
    load_models: bool = False,
    compare_quantized: bool = False,
) -> DoctorReport:
    """Diagnostic complet ; ``config`` : chemin d'un workflow à contrôler (facultatif).

    ``compare_quantized`` (0.5.0): for each ``gliner-onnx`` point, load the fp32 and the
    INT8 models of the export and compare them on the point's examples (same best label,
    largest probability gap). Loads models, like ``load_models``.
    """
    report = DoctorReport(config=None if config is None else str(config))
    _check_python(report)
    workflow = DoctorReport()
    needed = (
        _check_config(workflow, config, load_models, compare_quantized)
        if config is not None
        else set()
    )
    _check_extras(report, needed)
    report.checks += workflow.checks
    _check_audit_key(report)
    return report


def _check_python(report: DoctorReport) -> None:
    version = ".".join(map(str, sys.version_info[:3]))
    required = ".".join(map(str, MIN_PYTHON))
    if sys.version_info[:2] >= MIN_PYTHON:
        report.add("python", "ok", f"Python {version} (≥ {required} requis)")
    else:
        report.add("python", "error", f"Python {version} : petri-decide demande ≥ {required}")
    if _installed("yaml"):
        report.add("pyyaml", "ok", "installé (dépendance du cœur : workflows YAML)")
    else:
        report.add("pyyaml", "error", "absent (dépendance du cœur) : pip install pyyaml")


def _check_extras(report: DoctorReport, needed: set[str]) -> None:
    for extra, (_, usage) in EXTRAS.items():
        missing = _missing_modules(extra)
        if not missing:
            report.add(f"extra {extra}", "ok", f"installé ({usage})")
            continue
        hint = f'pip install "petri-decide[{extra}]"'
        if extra in needed:
            report.add(
                f"extra {extra}",
                "error",
                f"requis par le workflow ({usage}) mais absent ({', '.join(missing)}) : {hint}",
            )
        else:
            report.add(f"extra {extra}", "info", f"absent, utile pour : {usage} ({hint})")


def _check_audit_key(report: DoctorReport) -> None:
    value = os.environ.get(DEFAULT_AUDIT_KEY_ENV)
    if not value:
        report.add(
            "clé d'audit",
            "warn",
            f"{DEFAULT_AUDIT_KEY_ENV} non définie : l'audit est chaîné (SHA-256) mais non "
            "signé ; en production, définissez une clé aléatoire (voir docs/production.md)",
        )
    elif len(value) < MIN_KEY_LENGTH:
        report.add(
            "clé d'audit",
            "error",
            f"{DEFAULT_AUDIT_KEY_ENV} trop courte : au moins {MIN_KEY_LENGTH} caractères "
            "aléatoires",
        )
    else:
        report.add("clé d'audit", "ok", f"{DEFAULT_AUDIT_KEY_ENV} définie : audit signé (HMAC)")


def _check_config(
    report: DoctorReport, config: str | Path, load_models: bool, compare_quantized: bool = False
) -> set[str]:
    from .orchestrator import Orchestrator

    needed: set[str] = set()
    cfg = _load_workflow(report, config)
    if cfg is None:
        return needed
    _check_executors(report, cfg, needed)
    _check_declared_code(report, cfg)
    entity_detectors = _entity_detectors(report, cfg, needed)
    gliner_points = _gliner_points(cfg, needed)
    if any(_missing_modules(extra) for extra in needed):
        report.add("orchestrateur", "error", "non construit : extra(s) manquant(s), voir plus haut")
        return needed

    try:
        orchestrator = Orchestrator(cfg, require_verified=False)
    except (PetriDecideError, OSError) as exc:
        report.add("orchestrateur", "error", str(exc))
        return needed
    loaded = all(
        _check_gliner(report, point, router_type, orchestrator, load_models)
        for point, router_type in gliner_points
    )
    for point, router_type in gliner_points:
        _check_examples(report, point, router_type, orchestrator)
        _check_prompt(report, point, router_type)
        _check_quantized(report, point, router_type)
        if compare_quantized:
            _compare_quantized(report, point, router_type, cfg.base_dir)
    # Control examples call the routers: only when the models are light (keywords) or
    # actually loaded.
    if load_models and loaded:
        loaded = _load_entity_detectors(report, orchestrator, entity_detectors)
    smoke = not (gliner_points or entity_detectors) or (load_models and loaded)
    try:
        verification = orchestrator.verify(smoke=smoke)
    except Exception as exc:  # noqa: BLE001 (diagnostic : un exemple qui plante est rapporté)
        report.add("vérification", "error", f"{type(exc).__name__}: {exc}")
        return needed
    _report_verification(report, verification, config, smoke)
    return needed


def _load_workflow(report: DoctorReport, config: str | Path) -> Any:
    """Loaded configuration, or ``None`` after reporting why it could not be read."""
    from .config.loader import load_config

    if str(config).endswith((".yaml", ".yml")) and not _installed("yaml"):
        report.add("workflow", "error", f"{config} : lecture YAML impossible sans PyYAML")
        return None
    try:
        cfg = load_config(config)
    except (PetriDecideError, OSError) as exc:
        report.add("workflow", "error", f"{config} : {exc}")
        return None
    report.add("workflow", "ok", f"{config} chargé")
    return cfg


def _check_executors(report: DoctorReport, cfg: Any, needed: set[str]) -> None:
    """Extras needed by the executors, and their API key variables."""
    for name, spec in sorted(cfg.executors.items()):
        kind = spec.get("type")
        if kind == "pydantic-ai":
            needed.add("pydantic-ai")
        if spec.get("output_type") or spec.get("output_model"):
            needed.add("pydantic")
        if kind in ("openai", "pydantic-ai"):
            _check_key(report, name, spec)


def _gliner_points(cfg: Any, needed: set[str]) -> list[tuple[Any, str]]:
    """Points routed by GLiNER (``(point, router type)``); their extra is added to ``needed``."""
    points = []
    for point in cfg.points:
        router_type = point.router.get("type", "keyword")
        if router_type in _ROUTER_EXTRAS:
            needed.add(_ROUTER_EXTRAS[router_type])
            points.append((point, router_type))
    return points


def _report_verification(
    report: DoctorReport, verification: Any, config: str | Path, smoke: bool
) -> None:
    if verification.ok:
        report.add("vérification", "ok", "preuve formelle réussie")
    else:
        kinds = sorted({v.kind for v in verification.violations})
        report.add(
            "vérification",
            "error",
            f"preuve formelle en échec ({', '.join(kinds)}) : petri-decide verify {config}",
        )
    for warning in verification.warnings:
        report.add("vérification", "warn", warning)
    if smoke and verification.smoke:
        failed = [s for s in verification.smoke if not s.ok]
        status: Status = "ok" if not failed else "warn"
        report.add(
            "exemples de contrôle",
            status,
            f"{len(verification.smoke) - len(failed)}/{len(verification.smoke)} conformes"
            + ("" if not failed else " : voir petri-decide verify"),
        )


def _entity_detectors(report: DoctorReport, cfg: Any, needed: set[str]) -> list[str]:
    """Declared ``gliner-entities`` detectors; they need the ``gliner`` extra."""
    names = sorted(name for name, spec in cfg.detectors.items() if "type" in spec)
    for name in names:
        needed.add("gliner")
        model = cfg.detectors[name].get("options", {}).get("model", "default model")
        report.add(
            f"détecteur {name}",
            "info",
            f"gliner-entities ({model}, PyTorch): pii rules OR GLiNER2 entities; model loaded "
            "on first use (doctor --load-models to load it now)",
        )
    return names


def _load_entity_detectors(report: DoctorReport, orchestrator: Any, names: list[str]) -> bool:
    """Load the ``gliner-entities`` models (``--load-models``); false if one fails."""
    ok = True
    for name in names:
        detector = next(
            gate.detectors[name] for gate in orchestrator.gates.values() if name in gate.detectors
        )
        load = getattr(detector, "load", None)
        if not callable(load):
            continue  # replaced by a detector passed in Python
        try:
            load()
        except Exception as exc:  # noqa: BLE001 (diagnostic: loading error reported)
            report.add(f"détecteur {name}", "error", f"model loading failed: {exc}")
            ok = False
        else:
            report.add(f"détecteur {name}", "ok", "gliner-entities model loaded")
    return ok


def _check_declared_code(report: DoctorReport, cfg: Any) -> None:
    """Code maison déclaré (détecteurs, routeurs ``python``) : nommé, car il sera exécuté."""
    for name, spec in sorted(cfg.detectors.items()):
        if "type" in spec:
            continue  # built-in type (gliner-entities): no declared code
        path = spec.get("class") or spec.get("callable")
        report.add(
            f"détecteur {name}",
            "info",
            f"détecteur maison {path} (code importé au chargement : fichier de confiance)",
        )
    for point in cfg.points:
        if point.router.get("type") == "python":
            report.add(
                f"routeur {point.name}",
                "info",
                f"routeur maison {point.router.get('class')} (code importé au chargement : "
                "fichier de confiance)",
            )


def _check_key(report: DoctorReport, name: str, spec: Mapping[str, Any]) -> None:
    where = f"exécutant {name}"
    env = spec.get("api_key_env")
    model = str(spec.get("model", ""))
    if not env and spec.get("type") == "pydantic-ai" and model.startswith("openai:"):
        env = "OPENAI_API_KEY"
    if env:
        if os.environ.get(env):
            report.add(where, "ok", f"variable {env} présente (valeur non affichée)")
        else:
            report.add(
                where,
                "error",
                f"variable {env} absente ou vide : définissez-la (voir .env.example) avant "
                "run ; aucune requête ne partira sans elle",
            )
        return
    host = urlparse(str(spec.get("base_url") or "http://localhost")).hostname or ""
    if host in _LOCAL_HOSTS:
        report.add(where, "ok", f"sans clé (serveur local {host})")
    elif spec.get("type") == "pydantic-ai" and not spec.get("base_url"):
        report.add(where, "info", f"modèle {model!r} : clé lue par le fournisseur lui-même")
    else:
        report.add(
            where,
            "warn",
            f"aucune api_key_env pour {host} : le serveur refusera probablement la requête "
            "(HTTP 401)",
        )


def _check_gliner(
    report: DoctorReport, point: Any, router_type: str, orchestrator: Any, load_models: bool
) -> bool:
    """Contrôle d'un routeur GLiNER ; faux si le chargement demandé a échoué."""
    where = f"routeur {point.name}"
    router = orchestrator.gates[point.name].router
    if load_models:
        try:
            router.load()
        except Exception as exc:  # noqa: BLE001 (diagnostic : erreur de chargement rapportée)
            report.add(where, "error", f"chargement du modèle impossible : {exc}")
            return False
        report.add(where, "ok", f"modèle {router_type} chargé")
        return True
    if router_type == "gliner-onnx":
        report.add(where, "ok", "export ONNX complet (chargement : doctor --load-models)")
        return True
    model = getattr(router, "model", "?")
    cached = _hf_cached(str(model))
    if cached is None:
        report.add(where, "info", f"modèle {model} : cache non vérifiable (huggingface_hub)")
    elif cached:
        report.add(where, "ok", f"modèle {model} présent dans le cache local")
    else:
        report.add(
            where,
            "warn",
            f"modèle {model} absent du cache local : téléchargé au premier appel (réseau "
            "requis) ; préchargez-le avec doctor --load-models",
        )
    return True


def _check_examples(report: DoctorReport, point: Any, router_type: str, orchestrator: Any) -> None:
    """Exemples d'un point GLiNER : few-shot transmis au modèle, ou contrôles seulement."""
    where = f"routeur {point.name}"
    count = sum(1 for ex in point.examples if ex.expect in point.label_names)
    sent = len(getattr(orchestrator.gates[point.name].router, "examples", ()) or ())
    if point.router.get("few_shot"):
        report.add(where, "ok", f"few-shot activé : {sent} exemple(s) transmis au modèle")
    elif count:
        report.add(
            where,
            "info",
            f"few-shot désactivé : les {count} examples ne servent que de contrôles "
            f"({router_type} ; few_shot: true pour les transmettre au modèle)",
        )


def _check_prompt(report: DoctorReport, point: Any, router_type: str) -> None:
    """An empty instruction on ``gliner-onnx`` relies on the historical English default."""
    legacy = "default_instruction" not in point.router
    if router_type == "gliner-onnx" and not point.instruction and legacy:
        report.add(
            f"routeur {point.name}",
            "info",
            "empty instruction: gliner-onnx sends 'Which label fits?' whereas gliner "
            "(PyTorch) sends none; set instruction (recommended) or "
            'router.default_instruction ("" for the gliner prompt)',
        )


def _check_quantized(report: DoctorReport, point: Any, router_type: str) -> None:
    """An INT8 ``model_file`` on ``gliner-onnx``: measured to change the label order."""
    from .routing.gliner import INT8_WARNING, is_quantized

    model_file = str(point.router.get("model_file", "model.onnx"))
    if router_type == "gliner-onnx" and is_quantized(model_file):
        report.add(f"routeur {point.name}", "warn", f"model_file {model_file}: {INT8_WARNING}")


def _compare_quantized(report: DoctorReport, point: Any, router_type: str, base_dir: Path) -> None:
    """fp32 vs INT8 on the point's examples (``doctor --compare-quantized``).

    Error if the configured model is INT8 and the best label differs on an example;
    warning if the configured model is fp32 (do not switch to INT8).
    """
    from dataclasses import replace
    from types import MappingProxyType

    from .routing.factory import build_router
    from .routing.gliner import is_quantized

    where = f"routeur {point.name}"
    if router_type != "gliner-onnx":
        report.add(where, "info", f"compare-quantized: only for gliner-onnx ({router_type})")
        return
    texts = [example.text for example in point.examples]
    if not texts:
        report.add(where, "info", "compare-quantized: the point has no examples to compare on")
        return
    configured = str(point.router.get("model_file", "model.onnx"))
    quantized = is_quantized(configured)
    files = ("model.onnx", configured) if quantized else (configured, "model_int8.onnx")
    try:
        fp32, int8 = (
            build_router(
                replace(point, router=MappingProxyType({**point.router, "model_file": name})),
                base_dir,
            )
            for name in files
        )
        pairs = [
            (
                fp32.probabilities(text, point.labels, point.instruction),
                int8.probabilities(text, point.labels, point.instruction),
            )
            for text in texts
        ]
    except Exception as exc:  # noqa: BLE001 (diagnostic: reported, not raised)
        report.add(where, "error" if quantized else "warn", f"compare-quantized: {exc}")
        return
    same = sum(max(a, key=a.__getitem__) == max(b, key=b.__getitem__) for a, b in pairs)
    gap = max(abs(a[n] - b.get(n, 0.0)) for a, b in pairs for n in a)
    message = (
        f"compare-quantized {files[1]} vs {files[0]} on {len(texts)} example(s): same best "
        f"label {same}/{len(texts)}, largest probability gap {gap:.3f}"
    )
    if same == len(texts):
        report.add(where, "ok", message + " (few examples: measure on a labeled set too)")
    elif quantized:
        report.add(where, "error", message + f"; use model_file: {files[0]}")
    else:
        report.add(where, "warn", message + f"; keep {files[0]}, do not switch to INT8")


def _hf_cached(model: str) -> bool | None:
    if Path(model).exists():
        return True
    try:
        from huggingface_hub import scan_cache_dir
    except ImportError:
        return None
    try:
        return any(repo.repo_id == model for repo in scan_cache_dir().repos)
    except Exception:  # noqa: BLE001 (cache absent ou illisible)
        return False


_SYMBOLS = {"ok": "✓", "info": "·", "warn": "⚠", "error": "✗"}


def render(report: DoctorReport) -> list[str]:
    """Lignes de la sortie texte de ``petri-decide doctor``."""
    lines = [f"petri-decide {report.version} — diagnostic"]
    lines += [f"{_SYMBOLS[c.status]} {c.name} : {c.message}" for c in report.checks]
    errors, warnings = report.count("error"), report.count("warn")
    verdict = "prêt" if report.ok else "à corriger"
    lines.append(f"bilan : {errors} erreur(s), {warnings} avertissement(s) — {verdict}")
    return lines
