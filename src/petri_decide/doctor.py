"""Diagnosis of the installation and of a workflow (``petri-decide doctor``).

No network call and no LLM request: the diagnosis reads the environment (Python version,
installed extras, key variables **present or not**, never their value), loads and
verifies the workflow, and checks access to the GLiNER models (export files, local
cache; actual loading only with ``load_models=True``).
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import math
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from ._version import __version__
from .audit.chain import (
    DEFAULT_AUDIT_KEY_ENV,
    MIN_KEY_BITS,
    MIN_KEY_LENGTH,
    RECOMMENDED_KEY_BITS,
    estimated_key_bits,
)
from .config.profile import DEFAULT_PROFILE, PRODUCTION_STRICT
from .errors import ConfigError, PetriDecideError

__all__ = [
    "EXTRAS",
    "MIN_PYTHON",
    "SAFE_TRANSFORMERS",
    "Check",
    "DoctorReport",
    "Status",
    "diagnose",
    "render",
]

Status = Literal["ok", "info", "warn", "error"]

MIN_PYTHON = (3, 11)

# extra → (required modules, usage)
EXTRAS: Mapping[str, tuple[tuple[str, ...], str]] = {
    "pydantic": (("pydantic",), "typed outputs (output_type)"),
    "pydantic-ai": (("pydantic_ai", "openai"), "executor type: pydantic-ai"),
    "gliner": (("gliner2", "torch", "transformers"), "router type: gliner"),
    "onnx": (("onnxruntime", "tokenizers", "numpy"), "router type: gliner-onnx"),
    "token-pii": (
        ("onnxruntime", "tokenizers", "numpy", "huggingface_hub"),
        "detector type: token-pii (backend onnx)",
    ),
    "token-pii-torch": (
        ("transformers", "torch", "huggingface_hub"),
        "detector type: token-pii, backend: transformers",
    ),
    "strands-decider": (
        ("strands_decider", "torch", "transformers", "peft", "huggingface_hub"),
        "router type: strands-decider (Strands Decider 2B)",
    ),
    "otel": (("opentelemetry",), "OpenTelemetry traces"),
}
_ROUTER_EXTRAS = {"strands-decider": "strands-decider", "gliner": "gliner", "gliner-onnx": "onnx"}
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}
SAFE_TRANSFORMERS = (5, 10, 0)
"""First transformers without the advisories known for 4.x (PYSEC-2026-2288, -2289, -2290,
-3929; measured with pip-audit, 0.6.0)."""
_SUPPLY = "supply chain"
_PROFILE = "profile"


@dataclass(frozen=True)
class Check:
    """One check: ``status`` is ``ok``, ``info``, ``warn`` or ``error``."""

    name: str
    status: Status
    message: str


@dataclass
class DoctorReport:
    """Result of :func:`diagnose`; ``ok`` is false as soon as a check is in error."""

    version: str = __version__
    config: str | None = None
    checks: list[Check] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """True if no check is in error (warnings do not change it)."""
        return not any(c.status == "error" for c in self.checks)

    def count(self, status: Status) -> int:
        """Number of checks with this status (``"ok"``, ``"warn"``, ``"error"``…)."""
        return sum(1 for c in self.checks if c.status == status)

    def add(self, name: str, status: Status, message: str) -> None:
        """Add the result of a check."""
        self.checks.append(Check(name, status, message))

    def to_dict(self) -> dict[str, Any]:
        """JSON representation (output of ``petri-decide doctor --json``)."""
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
    profile: str | None = None,
) -> DoctorReport:
    """Full diagnosis; ``config``: path of a workflow to check (optional).

    ``compare_quantized`` (0.5.0): for each ``gliner-onnx`` point, load the fp32 and the
    INT8 models of the export and compare them on the point's examples (same best label,
    largest probability gap). Loads models, like ``load_models``.

    ``profile``: check the workflow against this profile (``production-strict``)
    instead of the one it declares (ADR 0006).
    """
    report = DoctorReport(config=None if config is None else str(config))
    _check_python(report)
    workflow = DoctorReport()
    needed = (
        _check_config(workflow, config, load_models, compare_quantized, profile)
        if config is not None
        else set()
    )
    _check_extras(report, needed)
    _check_transformers(report)
    report.checks += workflow.checks
    _check_audit_key(report)
    return report


def _check_python(report: DoctorReport) -> None:
    version = ".".join(map(str, sys.version_info[:3]))
    required = ".".join(map(str, MIN_PYTHON))
    if sys.version_info[:2] >= MIN_PYTHON:
        report.add("python", "ok", f"Python {version} (≥ {required} required)")
    else:
        report.add("python", "error", f"Python {version}: petri-decide requires ≥ {required}")
    if _installed("yaml"):
        report.add("pyyaml", "ok", "installed (core dependency: YAML workflows)")
    else:
        report.add("pyyaml", "error", "missing (core dependency): pip install pyyaml")


def _check_extras(report: DoctorReport, needed: set[str]) -> None:
    for extra, (_, usage) in EXTRAS.items():
        missing = _missing_modules(extra)
        if not missing:
            report.add(f"extra {extra}", "ok", f"installed ({usage})")
            continue
        hint = f'pip install "petri-decide[{extra}]"'
        if extra in needed:
            report.add(
                f"extra {extra}",
                "error",
                f"required by the workflow ({usage}) but missing ({', '.join(missing)}): {hint}",
            )
        else:
            report.add(f"extra {extra}", "info", f"missing, useful for: {usage} ({hint})")


def _dist_version(name: str) -> str | None:
    """Installed version of a distribution (``None``: not installed)."""
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _release(version: str) -> tuple[int, ...]:
    """``"5.10.0rc1"`` → ``(5, 10, 0)`` (no dependency on ``packaging``)."""
    numbers = []
    for part in version.split(".")[:3]:
        match = re.match(r"\d+", part)
        if match is None:
            break
        numbers.append(int(match.group()))
    return tuple(numbers)


def _check_transformers(report: DoctorReport) -> None:
    """Warn if the installed transformers has known vulnerabilities (SecOps E3)."""
    version = _dist_version("transformers")
    if version is None:
        return
    if _release(version) < SAFE_TRANSFORMERS:
        report.add(
            _SUPPLY,
            "warn",
            f"transformers {version} installed: versions < 5.10.0 have published "
            "vulnerabilities (PYSEC-2026-2288, -2289, -2290, -3929: code execution when "
            'loading a model, path traversal); pip install -U "petri-decide[gliner]"',
        )
    else:
        report.add(_SUPPLY, "ok", f"transformers {version} (≥ 5.10.0)")


def token_pii_settings(name: str, options: Mapping[str, Any]) -> dict[str, Any]:
    """Effective ``token-pii`` options (defaults applied, no import, no file read)."""
    from .routing.token_pii import resolved_options

    return resolved_options(name, options)


def _local_model(model: str, base_dir: Path) -> bool:
    """True if ``model`` designates a local directory rather than a Hugging Face repository."""
    path = Path(model).expanduser()
    return path.is_absolute() or model.startswith(".") or (base_dir / path).exists()


def _check_strands_decider_pin(
    report: DoctorReport, name: str, router: Any, base_dir: Path
) -> None:
    """Pin of a ``strands-decider`` router: commit and sha256 (0.8.0).

    A local ``model`` is resolved as the router does: from the configuration folder
    (0.8.0 review RC-02), never from the current directory.
    """
    from .routing.gliner import is_pinned_revision
    from .routing.strands_decider import DEFAULT_MODEL, DEFAULT_REVISION, resolve_local_model

    where = f"router {name}"
    model = str(router.get("model", DEFAULT_MODEL))
    revision = router.get("revision") or (DEFAULT_REVISION if model == DEFAULT_MODEL else None)
    hashes = "sha256" in router or (model == DEFAULT_MODEL and revision == DEFAULT_REVISION)
    try:
        local = resolve_local_model(model, base_dir)
    except ConfigError as exc:
        report.add(_SUPPLY, "error", f"{where}: {exc}")
        return
    if local is not None:
        status: Status = "ok" if router.get("sha256") else "warn"
        detail = "files pinned by sha256" if status == "ok" else "local files without sha256"
        report.add(_SUPPLY, status, f"{where}: strands-decider {model}: {detail}")
    elif is_pinned_revision(revision):
        extra = " and sha256 of its files" if hashes else ""
        commit = str(revision)[:12]
        report.add(
            _SUPPLY, "ok", f"{where}: strands-decider {model} pinned (commit {commit}{extra})"
        )
    else:
        report.add(
            _SUPPLY,
            "warn",
            f"{where}: strands-decider {model} not pinned by a commit; pin it: "
            "revision: <40-character commit>",
        )


def _check_supply_chain(report: DoctorReport, cfg: Any) -> None:
    """GLiNER models without pinned revision, ONNX exports without SHA-256 (0.6.0, E3)."""
    from .routing.gliner import DEFAULT_MODEL, RUNTIME_FILE, is_pinned_revision

    pinned: list[tuple[str, str, Any]] = []
    for point in cfg.points:
        router = point.router
        kind = router.get("type", "keyword")
        if kind == "gliner":
            pinned.append(
                (
                    f"router {point.name}",
                    str(router.get("model", DEFAULT_MODEL)),
                    router.get("revision"),
                )
            )
        elif kind == "strands-decider":
            _check_strands_decider_pin(report, point.name, router, cfg.base_dir)
        elif kind == "gliner-onnx":
            where = f"router {point.name}"
            if RUNTIME_FILE in (router.get("sha256") or {}):
                report.add(_SUPPLY, "ok", f"{where}: {RUNTIME_FILE} pinned by sha256")
            else:
                report.add(
                    _SUPPLY,
                    "warn",
                    f"{where}: the export's {RUNTIME_FILE} is executed without integrity "
                    f"check; pin it: sha256: {{{RUNTIME_FILE}: <sha256sum>}} (and the model "
                    "file)",
                )
    for name, spec in sorted(cfg.detectors.items()):
        options = spec.get("options", {})
        if spec.get("type") == "gliner-entities":
            pinned.append(
                (
                    f"detector {name}",
                    str(options.get("model", DEFAULT_MODEL)),
                    options.get("revision"),
                )
            )
        elif spec.get("type") == "token-pii":
            settings = token_pii_settings(name, options)
            pinned.append((f"detector {name}", settings["model"], settings["revision"]))
            if settings["sha256"]:
                count = len(settings["sha256"])
                report.add(_SUPPLY, "ok", f"detector {name}: {count} file(s) pinned by sha256")
            else:
                report.add(
                    _SUPPLY,
                    "info",
                    f"detector {name}: model files without sha256 check; pin them: "
                    "sha256: {file: <sha256sum>}",
                )
    for where, model, revision in pinned:
        if _local_model(model, cfg.base_dir):
            continue
        if is_pinned_revision(revision if isinstance(revision, str) else None):
            report.add(_SUPPLY, "ok", f"{where}: {model} pinned at {revision}")
        elif revision is None:
            report.add(
                _SUPPLY,
                "warn",
                f"{where}: model {model} without revision: a new upload of the repository "
                "changes the model silently; pin it: revision: <40-character commit>",
            )
        else:
            report.add(
                _SUPPLY,
                "warn",
                f"{where}: model {model} at revision {revision!r}, a branch or tag that can "
                "move; pin a full commit (40 hexadecimal characters)",
            )


def _check_audit_key(report: DoctorReport) -> None:
    value = os.environ.get(DEFAULT_AUDIT_KEY_ENV)
    if not value:
        report.add(
            "audit key",
            "warn",
            f"{DEFAULT_AUDIT_KEY_ENV} not set: the audit is chained (SHA-256) but not "
            "signed; in production, set a random key (see docs/production.md)",
        )
    elif len(value) < MIN_KEY_LENGTH:
        report.add(
            "audit key",
            "error",
            f"{DEFAULT_AUDIT_KEY_ENV} too short: at least {MIN_KEY_LENGTH} random characters",
        )
    elif (bits := estimated_key_bits(value)) < MIN_KEY_BITS:
        report.add(
            "audit key",
            "error",
            f"{DEFAULT_AUDIT_KEY_ENV} too weak: estimated entropy {math.floor(bits)} bits (at "
            f"least {MIN_KEY_BITS}; repeated characters, sequence, keyboard row or common "
            "word?); use secrets.token_urlsafe(32)",
        )
    elif bits < RECOMMENDED_KEY_BITS:
        report.add(
            "audit key",
            "warn",
            f"{DEFAULT_AUDIT_KEY_ENV} set but weak: estimated entropy {math.floor(bits)} bits (< "
            f"{RECOMMENDED_KEY_BITS} recommended); use secrets.token_urlsafe(32)",
        )
    else:
        report.add("audit key", "ok", f"{DEFAULT_AUDIT_KEY_ENV} set: signed audit (HMAC)")


def _check_config(
    report: DoctorReport,
    config: str | Path,
    load_models: bool,
    compare_quantized: bool = False,
    profile: str | None = None,
) -> set[str]:
    from .orchestrator import Orchestrator

    needed: set[str] = set()
    cfg = _load_workflow(report, config)
    if cfg is None:
        return needed
    _check_executors(report, cfg, needed)
    _check_declared_code(report, cfg)
    _check_supply_chain(report, cfg)
    entity_detectors = _entity_detectors(report, cfg, needed)
    gliner_points = _gliner_points(cfg, needed)
    if any(_missing_modules(extra) for extra in needed):
        report.add("orchestrator", "error", "not built: missing extra(s), see above")
        return needed

    try:
        orchestrator = Orchestrator(cfg, require_verified=False, profile=DEFAULT_PROFILE)
    except (PetriDecideError, OSError) as exc:
        report.add("orchestrator", "error", str(exc))
        return needed
    _check_profile(report, orchestrator, profile)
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
    except Exception as exc:  # noqa: BLE001 (diagnosis: a crashing example is reported)
        report.add("verification", "error", f"{type(exc).__name__}: {exc}")
        return needed
    _report_verification(report, verification, config, smoke)
    return needed


def _check_profile(report: DoctorReport, orchestrator: Any, profile: str | None) -> None:
    """Checks of the ``production-strict`` profile that do not need the runtime objects."""
    from .profiles import StrictProfile, workflow_findings

    try:
        strict = StrictProfile(profile, None, orchestrator.config)
    except ConfigError as exc:
        report.add(_PROFILE, "error", str(exc))
        return
    if not strict.strict:
        return
    findings = workflow_findings(
        orchestrator.config,
        orchestrator.gates,
        orchestrator.executors,
        orchestrator.humans,
        orchestrator._guarded,
        keyed=orchestrator._hasher.keyed,
        verified=orchestrator.verify(smoke=False).ok,  # proof of the net (unverified_net)
    )
    for finding in findings:
        justification = strict.exceptions.get(finding.code)
        if justification is None:
            report.add(_PROFILE, "error", str(finding))
        else:
            report.add(_PROFILE, "warn", f"{finding} (exception: {justification})")
    if not findings:
        report.add(_PROFILE, "ok", f"{PRODUCTION_STRICT}: workflow checks passed")
    report.add(
        _PROFILE,
        "info",
        "audit destination, checkpoint store and parallelism are checked at startup "
        "(run / resume: --audit FILE --checkpoints DIR)",
    )


def _load_workflow(report: DoctorReport, config: str | Path) -> Any:
    """Loaded configuration, or ``None`` after reporting why it could not be read."""
    from .config.loader import load_config

    if str(config).endswith((".yaml", ".yml")) and not _installed("yaml"):
        report.add("workflow", "error", f"{config}: cannot read YAML without PyYAML")
        return None
    try:
        cfg = load_config(config)
    except (PetriDecideError, OSError) as exc:
        report.add("workflow", "error", f"{config}: {exc}")
        return None
    report.add("workflow", "ok", f"{config} loaded")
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
        report.add("verification", "ok", "formal proof succeeded")
    else:
        kinds = sorted({v.kind for v in verification.violations})
        report.add(
            "verification",
            "error",
            f"formal proof failed ({', '.join(kinds)}): petri-decide verify {config}",
        )
    for warning in verification.warnings:
        report.add("verification", "warn", warning)
    if smoke and verification.smoke:
        failed = [s for s in verification.smoke if not s.ok]
        status: Status = "ok" if not failed else "warn"
        report.add(
            "control examples",
            status,
            f"{len(verification.smoke) - len(failed)}/{len(verification.smoke)} as expected"
            + ("" if not failed else ": see petri-decide verify"),
        )


def _entity_detectors(report: DoctorReport, cfg: Any, needed: set[str]) -> list[str]:
    """Declared built-in model detectors (``gliner-entities``, ``token-pii``) and their extra."""
    names = sorted(name for name, spec in cfg.detectors.items() if "type" in spec)
    for name in names:
        spec = cfg.detectors[name]
        options = spec.get("options", {})
        if spec["type"] == "token-pii":
            settings = token_pii_settings(name, options)
            backend = settings["backend"]
            needed.add("token-pii" if backend == "onnx" else "token-pii-torch")
            message = (
                f"token-pii ({settings['model']}, backend {backend}): pii rules OR "
                "token-classification model"
            )
        else:
            needed.add("gliner")
            model = options.get("model", "default model")
            message = f"gliner-entities ({model}, PyTorch): pii rules OR GLiNER2 entities"
        report.add(
            f"detector {name}",
            "info",
            f"{message}; model loaded on first use (doctor --load-models to load it now)",
        )
    return names


def _load_entity_detectors(report: DoctorReport, orchestrator: Any, names: list[str]) -> bool:
    """Load the built-in model detectors (``--load-models``); false if one fails."""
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
            report.add(f"detector {name}", "error", f"model loading failed: {exc}")
            ok = False
        else:
            describe = getattr(detector, "describe", None)
            kind = describe().get("type") if callable(describe) else None
            report.add(f"detector {name}", "ok", f"{kind or 'gliner-entities'} model loaded")
    return ok


def _check_declared_code(report: DoctorReport, cfg: Any) -> None:
    """Custom code declared (detectors, ``python`` routers): named, since it will run."""
    for name, spec in sorted(cfg.detectors.items()):
        if "type" in spec:
            continue  # built-in type (gliner-entities, token-pii): no declared code
        path = spec.get("class") or spec.get("callable")
        report.add(
            f"detector {name}",
            "info",
            f"custom detector {path} (code imported at load time: trusted file)",
        )
    for point in cfg.points:
        if point.router.get("type") == "python":
            report.add(
                f"router {point.name}",
                "info",
                f"custom router {point.router.get('class')} (code imported at load time: "
                "trusted file)",
            )


def _check_key(report: DoctorReport, name: str, spec: Mapping[str, Any]) -> None:
    where = f"executor {name}"
    env = spec.get("api_key_env")
    model = str(spec.get("model", ""))
    if not env and spec.get("type") == "pydantic-ai" and model.startswith("openai:"):
        env = "OPENAI_API_KEY"
    if env:
        if os.environ.get(env):
            report.add(where, "ok", f"variable {env} present (value not shown)")
        else:
            report.add(
                where,
                "error",
                f"variable {env} absent or empty: set it (see .env.example) before run; "
                "no request will go out without it",
            )
        return
    if spec.get("type") == "pydantic-ai" and not spec.get("base_url"):
        # Provider model ("mistral:small"…): no server of ours, the provider reads its key.
        report.add(where, "info", f"model {model!r}: key read by the provider itself")
        return
    host = urlparse(str(spec.get("base_url") or "http://localhost")).hostname or ""
    if host in _LOCAL_HOSTS:
        report.add(where, "ok", f"no key (local server {host})")
    else:
        report.add(
            where,
            "warn",
            f"no api_key_env for {host}: the server will probably refuse the request (HTTP 401)",
        )


def _check_gliner(
    report: DoctorReport, point: Any, router_type: str, orchestrator: Any, load_models: bool
) -> bool:
    """Check of a GLiNER router; false if the requested loading failed."""
    where = f"router {point.name}"
    router = orchestrator.gates[point.name].router
    if load_models:
        try:
            router.load()
        except Exception as exc:  # noqa: BLE001 (diagnosis: loading error reported)
            report.add(where, "error", f"cannot load the model: {exc}")
            return False
        report.add(where, "ok", f"model {router_type} loaded")
        return True
    if router_type == "gliner-onnx":
        report.add(where, "ok", "complete ONNX export (loading: doctor --load-models)")
        return True
    model = getattr(router, "model", "?")
    cached = _hf_cached(str(model))
    if cached is None:
        report.add(where, "info", f"model {model}: cache not checkable (huggingface_hub)")
    elif cached:
        report.add(where, "ok", f"model {model} present in the local cache")
    else:
        report.add(
            where,
            "warn",
            f"model {model} not in the local cache: downloaded on the first call (network "
            "required); preload it with doctor --load-models",
        )
    if router_type == "strands-decider":
        _check_strands_base_model(report, where, router)
    return True


def _check_strands_base_model(report: DoctorReport, where: str, router: Any) -> None:
    """Base model (Qwen torso) of a ``strands-decider`` router, without any download (0.8.1).

    The checkpoint alone does not run: the torso is fetched from the base model on load.
    Before 0.8.1 ``doctor`` said nothing about it, so a green diagnosis could still end on
    a failed load (every request on ``router_error``). Only the local cache is looked at:
    revision and file hashes are checked at load time (``doctor --load-models``).
    """
    base_model, base_revision = router._described_base()
    if base_model is None:
        report.add(
            where,
            "info",
            "base model named by the checkpoint: not verified before loading "
            "(doctor --load-models)",
        )
        return
    cached = _hf_cached(base_model)
    revision = f" at {base_revision[:12]}" if base_revision else ""
    if cached is None:
        report.add(
            where,
            "info",
            f"base model {base_model}{revision}: cache not checkable (huggingface_hub), "
            "not verified (doctor --load-models)",
        )
    elif cached:
        report.add(
            where,
            "ok",
            f"base model {base_model}{revision} present in the local cache (revision and file "
            "hashes are verified at load: doctor --load-models)",
        )
    else:
        report.add(
            where,
            "warn",
            f"base model {base_model}{revision} not in the local cache: downloaded on the "
            "first call (network required); preload it with doctor --load-models",
        )


def _check_examples(report: DoctorReport, point: Any, router_type: str, orchestrator: Any) -> None:
    """Examples of a GLiNER point: few-shot passed to the model, or checks only."""
    if router_type == "strands-decider":  # no few-shot: the examples are checks only
        return
    where = f"router {point.name}"
    count = sum(1 for ex in point.examples if ex.expect in point.label_names)
    sent = len(getattr(orchestrator.gates[point.name].router, "examples", ()) or ())
    if point.router.get("few_shot"):
        report.add(where, "ok", f"few-shot enabled: {sent} example(s) passed to the model")
    elif count:
        report.add(
            where,
            "info",
            f"few-shot disabled: the {count} examples only serve as checks "
            f"({router_type}; few_shot: true to pass them to the model)",
        )


def _check_prompt(report: DoctorReport, point: Any, router_type: str) -> None:
    """An empty instruction on ``gliner-onnx`` relies on the historical English default."""
    legacy = "default_instruction" not in point.router
    if router_type == "gliner-onnx" and not point.instruction and legacy:
        report.add(
            f"router {point.name}",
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
        report.add(f"router {point.name}", "warn", f"model_file {model_file}: {INT8_WARNING}")


def _compare_quantized(report: DoctorReport, point: Any, router_type: str, base_dir: Path) -> None:
    """fp32 vs INT8 on the point's examples (``doctor --compare-quantized``).

    Error if the configured model is INT8 and the best label differs on an example;
    warning if the configured model is fp32 (do not switch to INT8).
    """
    from dataclasses import replace
    from types import MappingProxyType

    from .routing.factory import build_router
    from .routing.gliner import is_quantized

    where = f"router {point.name}"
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
    except Exception:  # noqa: BLE001 (cache missing or unreadable)
        return False


_SYMBOLS = {"ok": "✓", "info": "·", "warn": "⚠", "error": "✗"}


def render(report: DoctorReport) -> list[str]:
    """Lines of the text output of ``petri-decide doctor``."""
    lines = [f"petri-decide {report.version} — diagnosis"]
    lines += [f"{_SYMBOLS[c.status]} {c.name}: {c.message}" for c in report.checks]
    errors, warnings = report.count("error"), report.count("warn")
    verdict = "ready" if report.ok else "to fix"
    lines.append(f"summary: {errors} error(s), {warnings} warning(s) — {verdict}")
    return lines
