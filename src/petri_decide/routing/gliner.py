"""Routeurs GLiNER2.5-Decide, exécutés **localement** sur CPU.

Les poids sont téléchargés depuis Hugging Face au premier lancement puis mis en
cache ; aucun service distant n'est appelé à l'inférence. Aucun entraînement n'est
nécessaire : le modèle lit le nom et la description de chaque label.

* :class:`GlinerRouter` : paquet ``gliner2`` + PyTorch (extra ``[gliner]``).
* :class:`GlinerOnnxRouter` : export ONNX du chemin de classification, avec
  onnxruntime, sans PyTorch (extra ``[onnx]``) ; la version INT8 est environ deux
  fois plus rapide sur CPU mais déplace les probabilités : **recalibrez** ensuite.

Pour le français, utilisez ``fastino/GLiNER2.5-multi-Decide``.
"""

from __future__ import annotations

import importlib
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .._importing import load_file_module
from ..errors import ConfigError
from .labels import LabelSpec

DEFAULT_MODEL = "fastino/GLiNER2.5-multi-Decide"
_TASK = "route"


def _label_map(labels: Sequence[LabelSpec]) -> dict[str, str | None]:
    return {label.name: label.description or None for label in labels}


class GlinerRouter:
    """GLiNER2 via l'API ``gliner2.classification`` (tâche mono-label, softmax)."""

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        device: str = "cpu",
        threads: int | None = None,
        examples: Sequence[tuple[str, str]] = (),
    ) -> None:
        try:
            if threads:
                torch: Any = importlib.import_module("torch")
                torch.set_num_threads(threads)
            classification: Any = importlib.import_module("gliner2.classification")
        except ModuleNotFoundError as exc:
            raise _missing(exc, "gliner", "gliner2[local] : PyTorch, transformers") from None
        self._schema_cls = classification.ClassificationSchema
        self._classifier = classification.Classifier.from_pretrained(model, device=device).eval()
        self.model = model
        self.device = device
        self._examples = tuple(examples)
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
        """Probabilités softmax des labels pour ``text``."""
        result = self._classifier.classify(text, self._schema(labels, instruction))
        return {str(k): float(v) for k, v in dict(result.probabilities(_TASK)).items()}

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


class GlinerOnnxRouter:
    """GLiNER2 exporté en ONNX, sans PyTorch (optimisé CPU).

    ``export_dir`` contient ``model.onnx`` (ou ``model_int8.onnx``),
    ``tokenizer.json`` et le runtime de référence ``gliner_onnx.py`` fourni avec
    l'export (par exemple ``nishparadox/gliner2.5-decide-onnx``).

    ``gliner_onnx.py`` est chargé depuis ce fichier précis, sous un nom de module propre
    à l'export (``sys.path`` n'est pas modifié durablement). C'est du code exécuté :
    n'utilisez qu'un export de confiance.
    """

    def __init__(
        self, export_dir: str | Path, *, model_file: str = "model.onnx", instruction: str = ""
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
        self._task_cls = runtime.Task
        self._model = runtime.GlinerOnnx(
            str(directory / model_file), str(directory / "tokenizer.json")
        )
        self.model_file = model_file
        self._default_instruction = instruction or "Which label fits?"

    def probabilities(
        self, text: str, labels: Sequence[LabelSpec], instruction: str
    ) -> Mapping[str, float]:
        """Probabilités des labels pour ``text`` via onnxruntime."""
        task = self._task_cls(_TASK, _label_map(labels), instruction or self._default_instruction)
        output = self._model.probabilities(text, [task])[_TASK]
        return {str(k): float(v) for k, v in dict(output).items()}

    def describe(self) -> dict[str, Any]:
        """Description pour la provenance."""
        return {"type": "gliner-onnx", "model_file": self.model_file}
