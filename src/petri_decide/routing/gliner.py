"""GLiNER2.5-Decide routers, run **locally** on CPU.

The weights are downloaded from Hugging Face on the first launch then cached; no remote
service is called at inference. No training is needed: the model reads the name and the
description of each label.

* :class:`GlinerRouter`: ``gliner2`` package + PyTorch (``[gliner]`` extra).
* :class:`GlinerOnnxRouter`: ONNX export of the classification path, with onnxruntime,
  without PyTorch (``[onnx]`` extra); the INT8 version is about twice as fast on CPU but
  shifts the probabilities: **recalibrate** afterwards.

For French, use ``fastino/GLiNER2.5-multi-Decide``.

**Lazy, shared loading.** Building a router only checks the dependencies and the files
(fast, clear errors at startup); the model itself (several seconds) is loaded on the
**first** call, or by :meth:`load`. Routers that designate the same model (same export
and same ONNX file, or same repository and same device) **share** a single instance in
the process, including across several orchestrators; inference on a shared instance is
serialized by a lock. ``shared=False`` gives an own instance; :func:`clear_shared_models`
releases the cache.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import inspect
import logging
import os
import re
import threading
import warnings
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar

from .._importing import load_file_module
from ..audit.hashing import stable_hash
from ..errors import ConfigError, SupplyChainWarning
from .labels import LabelSpec

__all__ = [
    "DEFAULT_MODEL",
    "DEFAULT_TASK",
    "INT8_WARNING",
    "LEGACY_ONNX_INSTRUCTION",
    "RESERVED_MARKERS",
    "RUNTIME_FILE",
    "TOKENIZER_FILE",
    "GlinerOnnxRouter",
    "GlinerRouter",
    "check_hashes",
    "check_prompt_text",
    "check_revision",
    "check_task_name",
    "clear_shared_models",
    "file_sha256",
    "is_pinned_revision",
    "is_quantized",
    "reserved_marker",
    "verify_hashes",
]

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
_REVISION = re.compile(r"^[\w][\w.\-/]*$")
_PINNED_REVISION = re.compile(r"^[0-9a-f]{40}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
RUNTIME_FILE = "gliner_onnx.py"
TOKENIZER_FILE = "tokenizer.json"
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
    """Model loaded only once, on demand (thread-safe)."""

    def __init__(self, factory: Callable[[], Any]) -> None:
        self._factory = factory
        self._value: Any = None
        self._load_lock = threading.Lock()
        self.lock = threading.Lock()  # serializes inference on the shared instance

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
    """Forget the shared GLiNER models (they are reloaded on next use)."""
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
            f"{where}: {marker!r} is reserved by the GLiNER2 prompt syntax (reserved: "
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
            f"{where}: invalid task name {value!r} (an identifier such as 'route' or 'intent')"
        )
    return value


def check_revision(value: Any, where: str) -> str | None:
    """Validate a Hugging Face ``revision`` (0.6.0): commit, tag or branch; ``None``: none.

    Only a full commit (40 hexadecimal characters) **pins** the model: a branch or a tag
    can move (see :func:`is_pinned_revision` and ``petri-decide doctor``).
    """
    if value is None:
        return None
    if not isinstance(value, str) or not _REVISION.match(value):
        raise ConfigError(
            f"{where}.revision: Git commit (40 hexadecimal characters), tag or branch "
            f"expected, got {value!r}"
        )
    return value


def is_pinned_revision(revision: str | None) -> bool:
    """True if ``revision`` is a full Git commit, the only reference that cannot move."""
    return revision is not None and bool(_PINNED_REVISION.match(revision))


def unpinned_model_warning(model: str, revision: str | None, where: str) -> str | None:
    """Warning for a Hub model not pinned by a full commit (second round of 0.6.0, E3).

    ``None`` for a pinned model or a local directory.
    """
    if is_pinned_revision(revision) or Path(model).exists():
        return None
    if revision is None:
        return (
            f"{where}: model {model} without revision: a new upload of the repository "
            "changes the model silently; pin it: revision: <40-character commit>"
        )
    return (
        f"{where}: model {model} at revision {revision!r}, a branch or tag that can move; "
        "pin it: revision: <40-character commit>"
    )


STRICT_SUPPLY_CHAIN_ENV = "PETRI_DECIDE_STRICT_SUPPLY_CHAIN"
_STRICT_ON = frozenset({"1", "true", "yes", "on"})
_STRICT_OFF = frozenset({"", "0", "false", "no", "off"})


def strict_supply_chain() -> bool:
    """True if ``PETRI_DECIDE_STRICT_SUPPLY_CHAIN`` asks for the strict mode (0.6.0, 3b).

    Python's ``-W error::petri_decide.SupplyChainWarning`` is ignored for an installed
    package (the filter is read before ``site-packages`` is importable), hence this
    variable. An unknown value is refused rather than read as "off".
    """
    value = os.environ.get(STRICT_SUPPLY_CHAIN_ENV, "").strip().lower()
    if value in _STRICT_ON:
        return True
    if value in _STRICT_OFF:
        return False
    raise ConfigError(
        f"{STRICT_SUPPLY_CHAIN_ENV}={value!r}: expected 1/true/yes/on or 0/false/no/off"
    )


def warn_supply_chain(message: str | None) -> str | None:
    """Log and emit :class:`~petri_decide.errors.SupplyChainWarning` (``None``: nothing).

    In strict mode (:func:`strict_supply_chain`), raise :class:`ConfigError` instead.
    """
    if message is not None:
        if strict_supply_chain():
            raise ConfigError(f"{message} (strict mode: {STRICT_SUPPLY_CHAIN_ENV}=1)")
        _LOG.warning("%s", message)
        warnings.warn(message, SupplyChainWarning, stacklevel=3)
    return message


def _hub_options(revision: str | None) -> dict[str, Any]:
    return {} if revision is None else {"revision": revision}


def file_sha256(path: Path) -> str:
    """SHA-256 of a file, read by blocks (an ONNX model weighs about 1 GB)."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def check_hashes(value: Any, allowed: Sequence[str], where: str) -> dict[str, str]:
    """Validate ``sha256: {file: hex digest}`` (0.6.0) without reading any file."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ConfigError(f"{where}.sha256: mapping {{file: sha256}} expected")
    checked: dict[str, str] = {}
    for name, digest in value.items():
        if name not in allowed:
            raise ConfigError(
                f"{where}.sha256: unknown file {name!r} (expected among {sorted(allowed)})"
            )
        if not isinstance(digest, str) or not _SHA256.match(digest.lower()):
            raise ConfigError(
                f"{where}.sha256.{name}: 64 hexadecimal characters expected (sha256sum)"
            )
        checked[str(name)] = digest.lower()
    return checked


def verify_hashes(directory: Path, hashes: Mapping[str, str], where: str) -> None:
    """Refuse an export whose files do not match their pinned SHA-256 (``ConfigError``)."""
    for name, expected in hashes.items():
        actual = file_sha256(directory / name)
        if actual != expected:
            raise ConfigError(
                f"{where}: {name} does not match its sha256 (expected {expected[:12]}…, "
                f"found {actual[:12]}…): export modified or corrupted; nothing was executed"
            )


class GlinerRouter:
    """GLiNER2 through the ``gliner2.classification`` API (single-label task, softmax).

    Thread-safe (0.6.0): the PyTorch model, possibly shared by several routers, is
    serialized by its own lock, so the gates add none (``thread_safe = True``).

    Args:
        model: Hugging Face repository of the model (default
            ``fastino/GLiNER2.5-multi-Decide``).
        device: PyTorch device (``"cpu"``, ``"cuda"``…).
        threads: number of PyTorch threads (``torch.set_num_threads``, a process-wide
            setting); ``None``: unchanged.
        examples: ``(text, label)`` pairs placed in the prompt (few-shot); empty by default
            (YAML key ``few_shot: true`` to put the point's ``examples`` there).
        shared: share the loaded model with the other routers of the same repository and
            the same ``device`` (``False``: own instance).
        task: task name at the start of the prompt (default ``"route"``); part of what the
            model reads, so it can be tuned like the instruction (recalibrate after a change).
        default_instruction: instruction sent when the point's instruction is empty
            (default ``""``: none, as gliner2 does).
        revision: Hugging Face revision of ``model`` (0.6.0). A full commit (40
            hexadecimal characters) pins the weights: without it, a new upload of the
            repository changes the model silently (``doctor`` warns).
    """

    thread_safe: ClassVar[bool] = True
    """0.6.0 (RevueCode M3): serialized internally, the gates add no lock."""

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
        revision: str | None = None,
    ) -> None:
        self.revision = check_revision(revision, "gliner")
        self.supply_chain_warning = warn_supply_chain(
            unpinned_model_warning(model, self.revision, "gliner")
        )
        """Unpinned model warning (second round of 0.6.0), listed by ``verify()``."""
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
            raise _missing(exc, "gliner", "gliner2[local]: PyTorch, transformers") from None
        self._schema_cls = classification.ClassificationSchema
        classifier_cls = classification.Classifier
        hub = _hub_options(self.revision)
        self._shared = _shared_model(
            ("gliner", model, device, *([f"revision={self.revision}"] if self.revision else [])),
            lambda: classifier_cls.from_pretrained(model, device=device, **hub).eval(),
            shared,
        )
        self.model = model
        self.device = device
        self._examples = tuple(examples)
        self.examples = self._examples
        """Few-shot examples passed to the model (empty: none)."""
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
        """Softmax probabilities of the labels for ``text`` (loads the model on first call)."""
        schema = self._schema(labels, instruction)
        classifier = self._shared.get()
        with self._shared.lock:
            result = classifier.classify(text, schema)
        return {str(k): float(v) for k, v in dict(result.probabilities(self.task)).items()}

    def load(self) -> GlinerRouter:
        """Load the model now (otherwise: on the first call); returns the router."""
        self._shared.get()
        return self

    @property
    def loaded(self) -> bool:
        """True if the model is already in memory."""
        return self._shared.loaded

    def describe(self) -> dict[str, Any]:
        """Description for the provenance: everything that changes the probabilities."""
        return {
            "type": "gliner",
            "model": self.model,
            "revision": self.revision,
            "device": self.device,
            "task": self.task,
            "default_instruction": self.default_instruction,
            "examples": stable_hash([list(pair) for pair in self.examples]),
        }


def _missing(exc: ModuleNotFoundError, extra: str, content: str) -> ConfigError:
    """Missing optional dependency → message that says what to install."""
    name = exc.name or str(exc)
    return ConfigError(
        f"router {'gliner-onnx' if extra == 'onnx' else 'gliner'}: module {name!r} "
        f'not found; install the extra: pip install "petri-decide[{extra}]" ({content})'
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
    """True if the ONNX runtime's ``Task`` accepts the ``examples`` argument."""
    return _accepts(task_cls, "examples")


def _check_threads(threads: int | None) -> None:
    """Refuse a ``gliner-onnx.threads`` value that is not a positive integer."""
    if threads is not None and (
        isinstance(threads, bool) or not isinstance(threads, int) or threads < 1
    ):
        raise ConfigError(f"gliner-onnx.threads: positive integer expected, got {threads!r}")


def _load_export(
    directory: Path, model_file: str, hashes: Mapping[str, str] | None = None
) -> tuple[Any, Path, Path, Path]:
    """Load the export runtime; return it with its file, the model and the tokenizer paths.

    The pinned SHA-256 (``hashes``) are checked **before** ``gliner_onnx.py`` is executed.
    """
    runtime_file = directory / RUNTIME_FILE
    if not runtime_file.is_file():
        raise ConfigError(
            f"incomplete GLiNER ONNX export: {runtime_file} not found (the "
            "gliner_onnx.py runtime is shipped with the export)"
        )
    model_path, tokenizer_path = directory / model_file, directory / TOKENIZER_FILE
    missing = [p.name for p in (model_path, tokenizer_path) if not p.is_file()]
    if missing:
        raise ConfigError(
            f"incomplete GLiNER ONNX export in {directory}: {', '.join(missing)} "
            "not found (check export_dir and model_file)"
        )
    verify_hashes(directory, hashes or {}, "gliner-onnx.sha256")
    try:
        runtime: Any = load_file_module(runtime_file, "petri_decide_gliner_onnx")
    except ModuleNotFoundError as exc:
        raise _missing(exc, "onnx", "onnxruntime, tokenizers, numpy") from None
    return runtime, runtime_file, model_path, tokenizer_path


def _engine_options(engine: Any, threads: int | None, runtime_file: Path) -> dict[str, Any]:
    """Keyword arguments of the export's ``GlinerOnnx`` (``threads`` only if requested)."""
    if threads is None:
        return {}
    if not _accepts(engine, "threads"):
        raise ConfigError(
            f"gliner-onnx: threads={threads} requested, but the GlinerOnnx of "
            f"{runtime_file} does not accept threads; use the reference gliner_onnx.py "
            "shipped with the export, or remove threads"
        )
    return {"threads": threads}


class GlinerOnnxRouter:
    """GLiNER2 exported to ONNX, without PyTorch (CPU-optimized).

    ``export_dir`` contains ``model.onnx`` (or ``model_int8.onnx``), ``tokenizer.json``
    and the reference runtime ``gliner_onnx.py`` shipped with the export (for example
    ``nishparadox/gliner2.5-decide-onnx``).

    ``examples`` (``(text, label)`` pairs, few-shot) are passed to the runtime as
    :class:`GlinerRouter` does: the reference runtime's ``Task`` places them in the prompt
    exactly like gliner2 (``[EXAMPLE] text [OUTPUT] label``; probabilities identical to
    PyTorch within 2e-6, measured). A runtime whose ``Task`` does not accept ``examples``
    is **refused** (``ConfigError``) when examples are requested, instead of silently
    ignoring them (0.4.0).

    ``gliner_onnx.py`` is loaded from this exact file, under a module name specific to the
    export (``sys.path`` is not modified permanently). It is executed code: only use a
    trusted export.

    Args:
        export_dir: export directory (``model.onnx``, ``tokenizer.json``, ``gliner_onnx.py``).
        model_file: model file in the export (``model_int8.onnx`` for INT8).
        instruction: legacy name of the default instruction; an empty value means
            ``"Which label fits?"``. Prefer ``default_instruction``.
        examples: ``(text, label)`` pairs placed in the prompt (few-shot).
        shared: share the ONNX session with the other routers of the same export and the
            same ``model_file`` (``False``: own instance).
        threads: onnxruntime intra-op threads (``SessionOptions.intra_op_num_threads``) for
            this session; ``None``: onnxruntime's default (all cores). The export's
            ``GlinerOnnx`` must accept ``threads`` (the reference runtime does), otherwise
            ``ConfigError``.
        task: task name at the start of the prompt (default ``"route"``).
        default_instruction: instruction sent when the point's instruction is empty;
            ``""`` sends none, exactly like the ``gliner`` router; ``None`` (default) keeps
            the historical ``"Which label fits?"`` (or ``instruction`` if given).
        sha256: ``{file: sha256}`` pinned digests of ``gliner_onnx.py``, the model file
            and/or ``tokenizer.json`` (0.6.0), checked before ``gliner_onnx.py`` is
            executed (``ConfigError`` on mismatch). Pin at least ``gliner_onnx.py``:
            ``doctor`` warns otherwise.
        serialize: one inference at a time on the session (0.6.0). ``False``
            (default): concurrent calls run in parallel, ``InferenceSession.run`` being
            thread-safe, like the reference runtime (onnxruntime + ``tokenizers``, no
            shared mutable state); set ``True`` for a runtime that is not.
    """

    thread_safe: ClassVar[bool] = True
    """0.6.0 (RevueCode M3): the gates call this router concurrently."""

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
        sha256: Mapping[str, str] | None = None,
        serialize: bool = False,
    ) -> None:
        if not isinstance(serialize, bool):
            raise ConfigError("gliner-onnx.serialize: expected true or false")
        self.serialize = serialize
        """One inference at a time on the session (0.6.0)."""
        self.task = check_prompt_text(check_task_name(task, "gliner-onnx.task"), "gliner-onnx.task")
        _check_threads(threads)
        self.sha256 = check_hashes(
            sha256, (RUNTIME_FILE, model_file, TOKENIZER_FILE), "gliner-onnx"
        )
        """Pinned digests, checked at construction (0.6.0)."""
        self.supply_chain_warning = warn_supply_chain(
            None
            if RUNTIME_FILE in self.sha256
            else f"gliner-onnx export {Path(export_dir).name}: {RUNTIME_FILE} is executed "
            f"without sha256 check; pin it: sha256: {{{RUNTIME_FILE}: <sha256sum>}} (and "
            "the model file)"
        )
        """Unpinned export warning (second round of 0.6.0), listed by ``verify()``."""
        runtime, runtime_file, model_path, tokenizer_path = _load_export(
            Path(export_dir), model_file, self.sha256
        )
        self.export_dir = str(export_dir)
        self._model_path = model_path
        self._model_sha256: str | None = self.sha256.get(model_file)
        self._runtime_sha256 = file_sha256(runtime_file)
        self._tokenizer_sha256 = file_sha256(tokenizer_path)
        self._model_size = model_path.stat().st_size
        self._task_cls = runtime.Task
        engine = runtime.GlinerOnnx
        options = _engine_options(engine, threads, runtime_file)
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
        """Few-shot examples passed to the model (empty: none)."""
        if self.examples and not _accepts_examples(self._task_cls):
            raise ConfigError(
                f"gliner-onnx: {len(self.examples)} few-shot example(s) requested, but the "
                f"Task of {runtime_file} does not accept examples; use the reference "
                "gliner_onnx.py shipped with the export, or remove few_shot: true"
            )
        self._task_options: dict[str, Any] = (
            {"examples": list(self.examples)} if self.examples else {}
        )

    def probabilities(
        self, text: str, labels: Sequence[LabelSpec], instruction: str
    ) -> Mapping[str, float]:
        """Probabilities of the labels for ``text`` through onnxruntime."""
        task = self._task_cls(
            self.task,
            _label_map(labels),
            instruction or self.default_instruction or None,
            **self._task_options,
        )
        model = self._shared.get()
        # No lock by default: InferenceSession.run is thread-safe (0.6.0, M3).
        with self._shared.lock if self.serialize else contextlib.nullcontext():
            output = model.probabilities(text, [task])[self.task]
        return {str(k): float(v) for k, v in dict(output).items()}

    @property
    def _model(self) -> Any:
        return self._shared.get()

    def load(self) -> GlinerOnnxRouter:
        """Load the model now (otherwise: on the first call); returns the router."""
        self._shared.get()
        return self

    @property
    def loaded(self) -> bool:
        """True if the model is already in memory."""
        return self._shared.loaded

    def content_fingerprint(self) -> str:
        """SHA-256 of the model file (pinned value, or computed once), for the calibration.

        Second round of 0.6.0 (RevueCode RC-N1): the calibration context is bound to the
        content of the export (model, runtime, tokenizer), not to its location.
        """
        if self._model_sha256 is None:
            self._model_sha256 = file_sha256(self._model_path)
        return self._model_sha256

    def describe(self) -> dict[str, Any]:
        """Description for the provenance: everything that changes the probabilities.

        Two different exports give different descriptions (fingerprints of the runtime
        and of the tokenizer, size of the model; its SHA-256 when it is pinned).
        """
        return {
            "type": "gliner-onnx",
            "export_dir": self.export_dir,
            "model_file": self.model_file,
            "model_size": self._model_size,
            "runtime_sha256": self._runtime_sha256,
            "tokenizer_sha256": self._tokenizer_sha256,
            "sha256": dict(self.sha256),
            "task": self.task,
            "default_instruction": self.default_instruction,
            "examples": stable_hash([list(pair) for pair in self.examples]),
            "threads": self.threads,
            "serialize": self.serialize,
        }
