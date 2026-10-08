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
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from .._importing import load_file_module
from ..errors import ConfigError
from .labels import LabelSpec

DEFAULT_MODEL = "fastino/GLiNER2.5-multi-Decide"
_TASK = "route"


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
    """

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        device: str = "cpu",
        threads: int | None = None,
        examples: Sequence[tuple[str, str]] = (),
        shared: bool = True,
    ) -> None:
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
                    _TASK,
                    _label_map(labels),
                    activation="softmax",
                    instruction=instruction or None,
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
        return {str(k): float(v) for k, v in dict(result.probabilities(_TASK)).items()}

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


def _accepts_examples(task_cls: Any) -> bool:
    """Vrai si le ``Task`` du runtime ONNX accepte l'argument ``examples``."""
    try:
        parameters = inspect.signature(task_cls).parameters
    except (TypeError, ValueError):
        return False
    return "examples" in parameters or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()
    )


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
        instruction: instruction utilisée quand celle du point est vide (défaut, et toujours
            depuis le YAML : ``"Which label fits?"``).
        examples: paires ``(texte, label)`` placées dans le prompt (few-shot).
        shared: partage la session ONNX avec les autres routeurs du même export et du même
            ``model_file`` (``False`` : instance propre).
    """

    def __init__(
        self,
        export_dir: str | Path,
        *,
        model_file: str = "model.onnx",
        instruction: str = "",
        examples: Sequence[tuple[str, str]] = (),
        shared: bool = True,
    ) -> None:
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
        self._shared = _shared_model(
            ("onnx", str(model_path.resolve()), str(tokenizer_path.resolve())),
            lambda: engine(str(model_path), str(tokenizer_path)),
            shared,
        )
        self.model_file = model_file
        self._default_instruction = instruction or "Which label fits?"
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
            _TASK,
            _label_map(labels),
            instruction or self._default_instruction,
            **self._task_options,
        )
        model = self._shared.get()
        with self._shared.lock:
            output = model.probabilities(text, [task])[_TASK]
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
