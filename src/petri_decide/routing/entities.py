"""Built-in ``gliner-entities`` detector: the ``pii`` rules OR GLiNER2 named entities.

The built-in ``pii`` detector (rules with checksums) sees structured identifiers
(e-mail, phone, IBAN, social security and card numbers) but no names and no postal
addresses. This detector keeps those rules and adds a GLiNER2 entity extraction pass
(PyTorch), declared in YAML:

.. code-block:: yaml

    detectors:
      pii_ner: {type: gliner-entities}            # defaults below
      # or replace the built-in detector (strictly stronger: the rules always run):
      # pii: {type: gliner-entities, options: {threshold: 0.15}}
    routing:
      detectors: [pii, pii_ner]

The text is flagged when the rules match (no model pass then) **or** when GLiNER2 finds
an entity of one of ``entities`` with a confidence ≥ ``threshold``; an entity of the
``person_label`` type counts only with at least ``min_person_words`` words (single first
names, artists and wake words were the main false alarms).

Defaults measured in the GLiNER2 study (``fastino/GLiNER2.5-multi-Decide``, French,
300 texts with personal data, 300 without): recall 258/300 (86.0 %) for 7/300 (2.3 %)
false alarms, against 52.7 % recall for the rules alone. The model is loaded on first use
(about 1.8 GB, 11 s measured) and an extraction took about 290 ms on a loaded CPU.

ONNX: the GLiNER2 ONNX export has no entity (span) head, so ``backend: onnx`` is refused
at load time instead of silently detecting nothing.
"""

from __future__ import annotations

import importlib
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar

from ..errors import ConfigError
from .detectors import detect_pii, normalize_for_detection
from .gliner import (
    DEFAULT_MODEL,
    _hub_options,
    _shared_model,
    check_prompt_text,
    check_revision,
    unpinned_model_warning,
    warn_supply_chain,
)

__all__ = [
    "DEFAULT_ENTITIES",
    "DEFAULT_PERSON_LABEL",
    "DEFAULT_THRESHOLD",
    "DETECTOR_TYPE",
    "OPTIONS",
    "GlinerEntitiesDetector",
    "build_entities_detector",
    "check_options",
]

DETECTOR_TYPE = "gliner-entities"
DEFAULT_ENTITIES: Mapping[str, str] = {
    "personne": "nom et prénom d'une personne",
    "email": "adresse e-mail",
    "telephone": "numéro de téléphone",
    "adresse": "adresse postale : numéro, rue, code postal",
    "iban": "numéro de compte bancaire IBAN",
    "numero_securite_sociale": "numéro de sécurité sociale",
    "carte_bancaire": "numéro de carte bancaire",
    "numero_identite": (
        "numéro de carte d'identité, de passeport, de permis de conduire ou fiscal"
    ),
}
"""Entity types (French, as measured) sent to GLiNER2: ``{type: description}``."""
DEFAULT_THRESHOLD = 0.1
DEFAULT_PERSON_LABEL = "personne"
OPTIONS = frozenset(
    {
        "model",
        "revision",
        "threshold",
        "min_person_words",
        "entities",
        "person_label",
        "backend",
        "device",
        "threads",
    }
)


def _where(name: str) -> str:
    return f"detectors.{name}" if name else DETECTOR_TYPE


class GlinerEntitiesDetector:
    """``text -> bool``: the built-in ``pii`` rules OR a GLiNER2 entity (see the module).

    Args:
        model: Hugging Face repository or local path of the GLiNER2 model.
        revision: Hugging Face revision (0.6.0); a full commit (40 hexadecimal characters)
            pins the weights, otherwise ``doctor`` warns.
        threshold: minimum entity confidence, in ]0, 1] (0.1 measured; gliner2's default
            0.5 gave 9.3 % recall).
        min_person_words: words required for an entity of ``person_label`` (≥ 1).
        entities: ``{type: description}`` sent to GLiNER2 (default: 8 French types).
        person_label: entity type filtered by ``min_person_words`` (``None``: no filter).
        backend: ``"torch"`` only; ``"onnx"`` is refused (no entity head in the export).
        device: PyTorch device.
        threads: PyTorch threads (``torch.set_num_threads``, process-wide); ``None``:
            unchanged.
        shared: share the loaded model with the other detectors of the same model and
            device.
        name: detector name, used in error messages.
    """

    thread_safe: ClassVar[bool] = True
    """0.6.0: the shared PyTorch model is serialized internally."""

    def __init__(
        self,
        *,
        model: str = DEFAULT_MODEL,
        revision: str | None = None,
        threshold: float = DEFAULT_THRESHOLD,
        min_person_words: int = 2,
        entities: Mapping[str, str] | None = None,
        person_label: str | None = DEFAULT_PERSON_LABEL,
        backend: str = "torch",
        device: str = "cpu",
        threads: int | None = None,
        shared: bool = True,
        name: str = "",
    ) -> None:
        where = _where(name)
        settings = _validated(
            where,
            model=model,
            revision=revision,
            threshold=threshold,
            min_person_words=min_person_words,
            entities=entities,
            person_label=person_label,
            backend=backend,
            device=device,
            threads=threads,
        )
        self.model: str = settings["model"]
        self.revision: str | None = settings["revision"]
        self.supply_chain_warning = warn_supply_chain(
            unpinned_model_warning(self.model, self.revision, where or "gliner-entities")
        )
        """Unpinned model warning (second round of 0.6.0), listed by ``verify()``."""
        self.threshold: float = settings["threshold"]
        self.min_person_words: int = settings["min_person_words"]
        self.entities: dict[str, str] = settings["entities"]
        self.person_label: str | None = settings["person_label"]
        self.threads: int | None = settings["threads"]
        self.device = str(device)
        try:
            if threads:
                torch: Any = importlib.import_module("torch")
                torch.set_num_threads(threads)
            gliner2: Any = importlib.import_module("gliner2")
        except ModuleNotFoundError as exc:
            raise ConfigError(
                f"{where} ({DETECTOR_TYPE}): module {exc.name or str(exc)!r} not found; "
                'install the extra: pip install "petri-decide[gliner]" (gliner2[local]: '
                "PyTorch, transformers)"
            ) from None
        extractor_cls = gliner2.AutoExtractor
        device_name = self.device
        hub = _hub_options(self.revision)
        self._shared = _shared_model(
            ("entities", model, device_name, *([f"revision={revision}"] if revision else [])),
            lambda: _eval(_from_pretrained(extractor_cls, model, hub, where), device_name),
            shared,
        )

    def describe(self) -> dict[str, Any]:
        """Description for the provenance (0.6.0)."""
        return {
            "type": DETECTOR_TYPE,
            "model": self.model,
            "revision": self.revision,
            "threshold": self.threshold,
            "min_person_words": self.min_person_words,
            "entities": dict(self.entities),
            "person_label": self.person_label,
            "device": self.device,
        }

    def __call__(self, text: str) -> bool:
        """True if ``text`` contains personal data (rules first, then GLiNER2)."""
        if detect_pii(text):
            return True  # structured identifier: no model pass needed
        # The model reads the normalized text (0.6.0): full-width characters, invisible
        # characters and URL/HTML encodings disturb it as much as the rules.
        return bool(self.entities_found(normalize_for_detection(text)))

    def entities_found(self, text: str) -> list[tuple[str, str, float | None]]:
        """Entities that raise the flag: ``(type, text, confidence)`` (GLiNER2 pass only)."""
        extractor = self._shared.get()
        with self._shared.lock:
            result = extractor.extract_entities(
                text, dict(self.entities), threshold=self.threshold, include_confidence=True
            )
        found: list[tuple[str, str, float | None]] = []
        for label, items in dict(result.get("entities", {})).items():
            for item in items or ():
                value, confidence = _item(item)
                if label == self.person_label and len(value.split()) < self.min_person_words:
                    continue
                found.append((str(label), value, confidence))
        return found

    def load(self) -> GlinerEntitiesDetector:
        """Load the model now (otherwise: on first use); returns the detector."""
        self._shared.get()
        return self

    @property
    def loaded(self) -> bool:
        """True if the model is already in memory."""
        return self._shared.loaded


def _validated(where: str, **options: Any) -> dict[str, Any]:
    """Checked options (no import): shared by the loader and the constructor."""
    backend = options.get("backend", "torch")
    if backend == "onnx":
        raise ConfigError(
            f"{where}.options.backend: onnx is not available for {DETECTOR_TYPE}: the "
            "GLiNER2 ONNX export has no entity (span) head, so it would detect nothing; "
            'use backend: torch (pip install "petri-decide[gliner]")'
        )
    if backend != "torch":
        raise ConfigError(f"{where}.options.backend: 'torch' expected, got {backend!r}")
    model = options.get("model", DEFAULT_MODEL)
    if not isinstance(model, str) or not model:
        raise ConfigError(f"{where}.options.model: non-empty text expected")
    if not isinstance(options.get("device", "cpu"), str):
        raise ConfigError(f"{where}.options.device: text expected")
    entities = options.get("entities")
    checked = _entities(DEFAULT_ENTITIES if entities is None else entities, where)
    person_label = options.get("person_label", DEFAULT_PERSON_LABEL)
    if person_label is not None and person_label not in checked:
        raise ConfigError(
            f"{where}.options.person_label: {person_label!r} is not one of the entities "
            f"{sorted(checked)} (null: no word filter)"
        )
    threads = options.get("threads")
    return {
        "model": model,
        "revision": check_revision(options.get("revision"), f"{where}.options"),
        "threshold": _threshold(options.get("threshold", DEFAULT_THRESHOLD), where),
        "min_person_words": _positive(
            options.get("min_person_words", 2), f"{where}.options.min_person_words"
        ),
        "entities": checked,
        "person_label": person_label,
        "threads": None if threads is None else _positive(threads, f"{where}.options.threads"),
    }


def check_options(name: str, options: Mapping[str, Any]) -> None:
    """Validate ``{type: gliner-entities}`` options at load time (no model, no import)."""
    unknown = sorted(set(options) - OPTIONS)
    if unknown:
        raise ConfigError(
            f"detectors.{name}.options: unknown key(s) {unknown} (allowed: {sorted(OPTIONS)})"
        )
    _validated(_where(name), **dict(options))


def _from_pretrained(extractor_cls: Any, model: str, hub: Mapping[str, Any], where: str) -> Any:
    """Load a GLiNER2 model; a model in another format gets a clear ConfigError (0.7.0).

    gliner2 reports a GLiNER v1 model (``gliner_config.json``, e.g. nvidia/gliner-PII) as a
    raw ``FileNotFoundError`` on ``config.json`` or a Hub ``EntryNotFound`` 404.
    """
    try:
        return extractor_cls.from_pretrained(model, **hub)
    except Exception as exc:
        if (Path(model) / "gliner_config.json").is_file():
            raise ConfigError(
                f"{where}: {model} is a GLiNER (v1) model (gliner_config.json): "
                f"{DETECTOR_TYPE} loads GLiNER2 models (config.json + model.safetensors, "
                "gliner2 library); use a custom detector (class: 'module:Class') with the "
                "gliner package, or type: token-pii for a token-classification model"
            ) from exc
        if isinstance(exc, FileNotFoundError) or "EntryNotFound" in type(exc).__name__:
            raise ConfigError(
                f"{where}: cannot load {model} as a GLiNER2 model ({type(exc).__name__}: "
                f"{str(exc).splitlines()[0][:200] if str(exc) else ''}): a file of the GLiNER2 "
                "format is missing (config.json, model.safetensors); GLiNER v1 models "
                "(gliner_config.json) are not supported by gliner-entities, use a custom "
                "detector or type: token-pii for a token-classification model"
            ) from exc
        raise


def _eval(extractor: Any, device: str) -> Any:
    to = getattr(extractor, "to", None)
    if device != "cpu" and callable(to):
        extractor = to(device)
    evaluate = getattr(extractor, "eval", None)
    return evaluate() if callable(evaluate) else extractor


def _item(item: Any) -> tuple[str, float | None]:
    if isinstance(item, Mapping):
        confidence = item.get("confidence")
        number = float(confidence) if isinstance(confidence, int | float) else None
        return str(item.get("text", "")), number
    return str(item), None


def _threshold(value: Any, where: str) -> float:
    is_number = isinstance(value, int | float) and not isinstance(value, bool)
    if not is_number or not math.isfinite(value) or not 0.0 < value <= 1.0:
        raise ConfigError(f"{where}.options.threshold: a number in ]0, 1] is expected")
    return float(value)


def _positive(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConfigError(f"{where}: positive integer expected, got {value!r}")
    return value


def _entities(value: Any, where: str) -> dict[str, str]:
    at = f"{where}.options.entities"
    if not isinstance(value, Mapping) or not value:
        raise ConfigError(f"{at}: non-empty mapping {{type: description}} expected")
    entities: dict[str, str] = {}
    for label, description in value.items():
        if not isinstance(label, str) or not label.strip():
            raise ConfigError(f"{at}: entity types are non-empty texts")
        if not isinstance(description, str):
            raise ConfigError(f"{at}.{label}: description text expected")
        check_prompt_text(label, f"{at}.{label}")
        check_prompt_text(description, f"{at}.{label}")
        entities[label] = description
    return entities


def build_entities_detector(name: str, options: Mapping[str, Any]) -> GlinerEntitiesDetector:
    """Detector declared as ``{type: gliner-entities, options: {...}}``."""
    check_options(name, options)
    return GlinerEntitiesDetector(name=name, **dict(options))
