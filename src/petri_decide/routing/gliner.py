"""Routeurs GLiNER2.5-Decide, exécutés **localement** sur CPU.

Les poids sont téléchargés depuis Hugging Face au premier lancement puis mis en
cache ; aucun service distant n'est appelé à l'inférence. Aucun entraînement n'est
nécessaire : le modèle lit le nom et la description de chaque label.

* :class:`GlinerRouter` : paquet ``gliner2`` + PyTorch (extra ``[gliner]``).
* :class:`GlinerOnnxRouter` : export ONNX du chemin de classification, avec
  onnxruntime, sans PyTorch (extra ``[onnx]``) ; la version INT8 est environ deux
  fois plus rapide sur CPU mais déplace les probabilités : **recalibrez** ensuite.

Pour le français, utilisez ``fastino/GLiNER2.5-multi-Decide``.

**Chargement paresseux et partagé.** La construction d'un routeur vérifie seulement les
dépendances et les fichiers (rapide, erreurs claires au démarrage) ; le modèle lui-même
(plusieurs secondes) est chargé au **premier** appel, ou par :meth:`load`. Les routeurs
qui désignent le même modèle (même export et même fichier ONNX, ou même dépôt et même
device) **partagent** une seule instance dans le processus, y compris entre plusieurs
orchestrateurs ; l'inférence sur une instance partagée est sérialisée par un verrou.
``shared=False`` donne une instance propre ; :func:`clear_shared_models` libère le cache.
"""

from __future__ import annotations

import importlib
import inspect
import logging
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from .._importing import load_file_module
from ..errors import ConfigError
from .labels import LabelSpec

DEFAULT_MODEL = "fastino/GLiNER2.5-multi-Decide"
DEFAULT_TASK = "route"
"""Task name written at the start of the GLiNER2 prompt (``route: <instruction> ...``)."""
LEGACY_ONNX_INSTRUCTION = "Which label fits?"
"""Instruction that ``gliner-onnx`` sends when the point's is empty (unless
``default_instruction`` is set); ``gliner`` (PyTorch) sends none."""
RESERVED_MARKERS = (
    "[P]",
    "[L]",
    "[C]",
    "[E]",
    "[R]",
    "[DESCRIPTION]",
    "[EXAMPLE]",
    "[OUTPUT]",
    "(",
    ")",
)
"""Strings reserved by the GLiNER2 prompt syntax: gliner2 refuses them (``SchemaError``) in
labels, descriptions, instruction, task name and few-shot examples, because they would
corrupt the alignment between logits and labels."""
_TASK_NAME = re.compile(r"^[^\W\d][\w-]*$")
_LOG = logging.getLogger(__name__)

INT8_WARNING = (
    "INT8 quantization changed the label order on the multilingual GLiNER2 export "
    "(measured: same best label for 35.6 % of 180 sentences, accuracy 38.3 % instead of "
    "59.4 % with model.onnx); recalibrating does not fix it. Prefer model.onnx, or measure "
    "with petri-decide doctor --compare-quantized"
)


def is_quantized(model_file: str) -> bool:
    """True if the ONNX file name designates an INT8 model (``model_int8.onnx``...)."""
    return "int8" in Path(model_file).name.lower()


class _SharedModel:
    """Modèle chargé une seule fois, à la demande (thread-safe)."""

    def __init__(self, factory: Callable[[], Any]) -> None:
        self._factory = factory
        self._value: Any = None
        self._load_lock = threading.Lock()
        self.lock = threading.Lock()  # sérialise l'inférence sur l'instance partagée

    @property
    def loaded(self) -> bool:
        return self._value is not None

    def get(self) -> Any:
        if self._value is None:
            with self._load_lock:
                if self._value is None:
                    self._value = self._factory()
        return self._value


_SHARED: dict[tuple[str, ...], _SharedModel] = {}
_SHARED_LOCK = threading.Lock()


def _shared_model(key: tuple[str, ...], factory: Callable[[], Any], share: bool) -> _SharedModel:
    if not share:
        return _SharedModel(factory)
    with _SHARED_LOCK:
        model = _SHARED.get(key)
        if model is None:
            model = _SHARED[key] = _SharedModel(factory)
        return model


def clear_shared_models() -> None:
    """Oublie les modèles GLiNER partagés (ils seront rechargés au prochain usage)."""
    with _SHARED_LOCK:
        _SHARED.clear()


def _label_map(labels: Sequence[LabelSpec]) -> dict[str, str | None]:
    return {label.name: label.description or None for label in labels}


def reserved_marker(value: str) -> str | None:
    """First GLiNER2 reserved marker found in ``value`` (``None`` if there is none).

    Args:
        value: text that goes into the GLiNER2 prompt.
    """
    return next((marker for marker in RESERVED_MARKERS if marker in value), None)


def check_prompt_text(value: str, where: str) -> str:
    """Refuses a text containing a GLiNER2 reserved marker (``ConfigError``); returns it.

    Args:
        value: text that goes into the GLiNER2 prompt.
        where: configuration path used in the error message.
    """
    marker = reserved_marker(value)
    if marker is not None:
        raise ConfigError(
            f"{where} : {marker!r} is reserved by the GLiNER2 prompt syntax (reserved: "
            f"{' '.join(RESERVED_MARKERS)}); gliner2 refuses it because it would corrupt the "
            "alignment between scores and labels"
        )
    return value


def check_task_name(value: Any, where: str) -> str:
    """Validates a GLiNER2 task name: an identifier such as ``route`` or ``intent``.

    Args:
        value: task name.
        where: configuration path used in the error message.
    """
    if not isinstance(value, str) or not _TASK_NAME.match(value):
        raise ConfigError(
            f"{where} : invalid task name {value!r} (an identifier such as 'route' or 'intent')"
        )
    return value


class GlinerRouter:
    """GLiNER2 via l'API ``gliner2.classification`` (tâche mono-label, softmax).

    Args:
        model: dépôt Hugging Face du modèle (défaut ``fastino/GLiNER2.5-multi-Decide``).
        device: périphérique PyTorch (``"cpu"``, ``"cuda"``…).
        threads: nombre de threads PyTorch (``torch.set_num_threads``, réglage global du
            processus) ; ``None`` : inchangé.
        examples: paires ``(texte, label)`` placées dans le prompt (few-shot) ; vide par défaut
            (clé YAML ``few_shot: true`` pour y mettre les ``examples`` du point).
        shared: partage le modèle chargé avec les autres routeurs du même dépôt et du même
            ``device`` (``False`` : instance propre).
        task: task name at the start of the prompt (default ``"route"``); part of what the
            model reads, so it can be tuned like the instruction (recalibrate after a change).
        default_instruction: instruction sent when the point's instruction is empty
            (default ``""``: none, as gliner2 does).
    """

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        device: str = "cpu",
        threads: int | None = None,
        examples: Sequence[tuple[str, str]] = (),
        shared: bool = True,
        task: str = DEFAULT_TASK,
        default_instruction: str = "",
    ) -> None:
        self.task = check_prompt_text(check_task_name(task, "gliner.task"), "gliner.task")
        self.default_instruction = check_prompt_text(
            default_instruction, "gliner.default_instruction"
        )
        try:
            if threads:
                torch: Any = importlib.import_module("torch")
                torch.set_num_threads(threads)
            classification: Any = importlib.import_module("gliner2.classification")
        except ModuleNotFoundError as exc:
            raise _missing(exc, "gliner", "gliner2[local] : PyTorch, transformers") from None
        self._schema_cls = classification.ClassificationSchema
        classifier_cls = classification.Classifier
        self._shared = _shared_model(
            ("gliner", model, device),
            lambda: classifier_cls.from_pretrained(model, device=device).eval(),
            shared,
        )
        self.model = model
        self.device = device
        self._examples = tuple(examples)
        self.examples = self._examples
        """Exemples few-shot transmis au modèle (vide : aucun)."""
        self._schemas: dict[tuple[Any, ...], Any] = {}
        self._lock = threading.Lock()

    def _schema(self, labels: Sequence[LabelSpec], instruction: str) -> Any:
        key = (tuple((label.name, label.description) for label in labels), instruction)
        with self._lock:
            if key not in self._schemas:
                self._schemas[key] = self._schema_cls().single(
                    self.task,
                    _label_map(labels),
                    activation="softmax",
                    instruction=instruction or self.default_instruction or None,
                    examples=self._examples,
                )
            return self._schemas[key]

    def probabilities(
        self, text: str, labels: Sequence[LabelSpec], instruction: str
    ) -> Mapping[str, float]:
        """Probabilités softmax des labels pour ``text`` (charge le modèle au premier appel)."""
        schema = self._schema(labels, instruction)
        classifier = self._shared.get()
        with self._shared.lock:
            result = classifier.classify(text, schema)
        return {str(k): float(v) for k, v in dict(result.probabilities(self.task)).items()}

    def load(self) -> GlinerRouter:
        """Charge le modèle maintenant (sinon : au premier appel) ; renvoie le routeur."""
        self._shared.get()
        return self

    @property
    def loaded(self) -> bool:
        """Vrai si le modèle est déjà en mémoire."""
        return self._shared.loaded

    def describe(self) -> dict[str, Any]:
        """Description pour la provenance."""
        return {"type": "gliner", "model": self.model, "device": self.device}


def _missing(exc: ModuleNotFoundError, extra: str, content: str) -> ConfigError:
    """Dépendance optionnelle absente → message qui dit quoi installer."""
    name = exc.name or str(exc)
    return ConfigError(
        f"routeur {'gliner-onnx' if extra == 'onnx' else 'gliner'} : module {name!r} "
        f'introuvable ; installez l\'extra : pip install "petri-decide[{extra}]" ({content})'
    )


def _accepts(callable_: Any, name: str) -> bool:
    """True if ``callable_`` accepts the keyword argument ``name`` (or ``**kwargs``)."""
    try:
        parameters = inspect.signature(callable_).parameters
    except (TypeError, ValueError):
        return False
    return name in parameters or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()
    )


def _accepts_examples(task_cls: Any) -> bool:
    """Vrai si le ``Task`` du runtime ONNX accepte l'argument ``examples``."""
    return _accepts(task_cls, "examples")


class GlinerOnnxRouter:
    """GLiNER2 exporté en ONNX, sans PyTorch (optimisé CPU).

    ``export_dir`` contient ``model.onnx`` (ou ``model_int8.onnx``),
    ``tokenizer.json`` et le runtime de référence ``gliner_onnx.py`` fourni avec
    l'export (par exemple ``nishparadox/gliner2.5-decide-onnx``).

    ``examples`` (paires ``(texte, label)``, few-shot) sont transmis au runtime comme le
    fait :class:`GlinerRouter` : le ``Task`` du runtime de référence les place dans le
    prompt exactement comme gliner2 (``[EXAMPLE] texte [OUTPUT] label`` ; probabilités
    identiques à PyTorch à 2e-6 près, mesuré). Un runtime dont le ``Task`` n'accepte pas
    ``examples`` est **refusé** (``ConfigError``) quand des exemples sont demandés, au lieu
    de les ignorer en silence (0.4.0).

    ``gliner_onnx.py`` est chargé depuis ce fichier précis, sous un nom de module propre
    à l'export (``sys.path`` n'est pas modifié durablement). C'est du code exécuté :
    n'utilisez qu'un export de confiance.

    Args:
        export_dir: dossier de l'export (``model.onnx``, ``tokenizer.json``, ``gliner_onnx.py``).
        model_file: fichier du modèle dans l'export (``model_int8.onnx`` pour l'INT8).
        instruction: legacy name of the default instruction; an empty value means
            ``"Which label fits?"``. Prefer ``default_instruction``.
        examples: paires ``(texte, label)`` placées dans le prompt (few-shot).
        shared: partage la session ONNX avec les autres routeurs du même export et du même
            ``model_file`` (``False`` : instance propre).
        threads: onnxruntime intra-op threads (``SessionOptions.intra_op_num_threads``) for
            this session; ``None``: onnxruntime's default (all cores). The export's
            ``GlinerOnnx`` must accept ``threads`` (the reference runtime does), otherwise
            ``ConfigError``.
        task: task name at the start of the prompt (default ``"route"``).
        default_instruction: instruction sent when the point's instruction is empty;
            ``""`` sends none, exactly like the ``gliner`` router; ``None`` (default) keeps
            the historical ``"Which label fits?"`` (or ``instruction`` if given).
    """

    def __init__(
        self,
        export_dir: str | Path,
        *,
        model_file: str = "model.onnx",
        instruction: str = "",
        examples: Sequence[tuple[str, str]] = (),
        shared: bool = True,
        threads: int | None = None,
        task: str = DEFAULT_TASK,
        default_instruction: str | None = None,
    ) -> None:
        self.task = check_prompt_text(check_task_name(task, "gliner-onnx.task"), "gliner-onnx.task")
        if threads is not None and (
            isinstance(threads, bool) or not isinstance(threads, int) or threads < 1
        ):
            raise ConfigError(f"gliner-onnx.threads : positive integer expected, got {threads!r}")
        directory = Path(export_dir)
        runtime_file = directory / "gliner_onnx.py"
        if not runtime_file.is_file():
            raise ConfigError(
                f"export GLiNER ONNX incomplet : {runtime_file} introuvable (le runtime "
                "gliner_onnx.py est fourni avec l'export)"
            )
        try:
            runtime: Any = load_file_module(runtime_file, "petri_decide_gliner_onnx")
        except ModuleNotFoundError as exc:
            raise _missing(exc, "onnx", "onnxruntime, tokenizers, numpy") from None
        model_path, tokenizer_path = directory / model_file, directory / "tokenizer.json"
        missing = [p.name for p in (model_path, tokenizer_path) if not p.is_file()]
        if missing:
            raise ConfigError(
                f"export GLiNER ONNX incomplet dans {directory} : {', '.join(missing)} "
                "introuvable(s) (vérifiez export_dir et model_file)"
            )
        self._task_cls = runtime.Task
        engine = runtime.GlinerOnnx
        options: dict[str, Any] = {}
        if threads is not None:
            if not _accepts(engine, "threads"):
                raise ConfigError(
                    f"gliner-onnx : threads={threads} requested, but the GlinerOnnx of "
                    f"{runtime_file} does not accept threads; use the reference gliner_onnx.py "
                    "shipped with the export, or remove threads"
                )
            options["threads"] = threads
        self._shared = _shared_model(
            (
                "onnx",
                str(model_path.resolve()),
                str(tokenizer_path.resolve()),
                *([f"threads={threads}"] if threads is not None else []),
            ),
            lambda: engine(str(model_path), str(tokenizer_path), **options),
            shared,
        )
        self.model_file = model_file
        self.threads = threads
        if is_quantized(model_file):
            _LOG.warning("gliner-onnx model_file %s: %s", model_file, INT8_WARNING)
        if default_instruction is None:
            default_instruction = instruction or LEGACY_ONNX_INSTRUCTION
        self.default_instruction = check_prompt_text(
            default_instruction, "gliner-onnx.default_instruction"
        )
        """Instruction sent when the point's is empty (``""``: none)."""
        self.examples = tuple((str(text), str(label)) for text, label in examples)
        """Exemples few-shot transmis au modèle (vide : aucun)."""
        if self.examples and not _accepts_examples(self._task_cls):
            raise ConfigError(
                f"gliner-onnx : {len(self.examples)} exemple(s) few-shot demandé(s), mais le "
                f"Task de {runtime_file} n'accepte pas examples ; utilisez le gliner_onnx.py "
                "de référence fourni avec l'export, ou retirez few_shot: true"
            )
        self._task_options: dict[str, Any] = (
            {"examples": list(self.examples)} if self.examples else {}
        )

    def probabilities(
        self, text: str, labels: Sequence[LabelSpec], instruction: str
    ) -> Mapping[str, float]:
        """Probabilités des labels pour ``text`` via onnxruntime."""
        task = self._task_cls(
            self.task,
            _label_map(labels),
            instruction or self.default_instruction or None,
            **self._task_options,
        )
        model = self._shared.get()
        with self._shared.lock:
            output = model.probabilities(text, [task])[self.task]
        return {str(k): float(v) for k, v in dict(output).items()}

    @property
    def _model(self) -> Any:
        return self._shared.get()

    def load(self) -> GlinerOnnxRouter:
        """Charge le modèle maintenant (sinon : au premier appel) ; renvoie le routeur."""
        self._shared.get()
        return self

    @property
    def loaded(self) -> bool:
        """Vrai si le modèle est déjà en mémoire."""
        return self._shared.loaded

    def describe(self) -> dict[str, Any]:
        """Description pour la provenance."""
        return {"type": "gliner-onnx", "model_file": self.model_file}
