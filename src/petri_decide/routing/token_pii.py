"""Built-in ``token-pii`` detector: the ``pii`` rules OR a token-classification PII model.

0.7.0. The built-in ``pii`` detector (rules with checksums) sees structured identifiers
but no names; this detector keeps the rules and adds a token-classification model
(BIO tags), declared in YAML:

.. code-block:: yaml

    detectors:
      pii: {type: token-pii}        # replaces the built-in pii (the rules always run)
      # pii_tok: {type: token-pii, options: {threshold: 0.5, flag: [personne]}}

Default model: ``Wismut/nym-pii-multilingual`` (MIT, mmBERT-base, 40 PII types, about 23
languages including French), pinned at a commit and by the SHA-256 of its files, run with
onnxruntime from its INT8 export (``backend: onnx``, no PyTorch, ``[token-pii]`` extra) or
with transformers (``backend: transformers``, ``[token-pii-torch]`` extra).

Defaults measured in the fr-search study (same 1556 texts as the GLiNER studies, rules OR
model): recall 312/360 (86.7 %) with the transformers weights, 310/360 (86.1 %) with the
INT8 export, against 282/360 (78.3 %) for ``gliner-entities``; 1/265 false alarm on the
SecOps clean messages (4/265); median latency about 16-21 ms on CPU. Only persons raise the
flag by default: the rules already cover e-mail, phone, IBAN, social security and card
numbers, and the model's other types (addresses, document numbers) added 15 to 30 false
alarms out of 265 clean messages.

The logits are decoded here (:func:`aggregate_simple`, transformers' ``"simple"``
aggregation), identically for both backends. The model reads the normalized text, in
windows of :data:`WINDOW_CHARS` characters overlapping by :data:`WINDOW_OVERLAP`.
"""

from __future__ import annotations

import importlib
import json
import math
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any, ClassVar, NamedTuple

from ..errors import ConfigError
from .detectors import detect_pii, normalize_for_detection
from .gliner import (
    _shared_model,
    check_hashes,
    check_revision,
    is_pinned_revision,
    verify_hashes,
    warn_supply_chain,
)

__all__ = [
    "BACKENDS",
    "DEFAULT_FLAG",
    "DEFAULT_LABELS",
    "DEFAULT_MIN_PERSON_WORDS",
    "DEFAULT_MODEL",
    "DEFAULT_REVISION",
    "DEFAULT_SHA256",
    "DEFAULT_THRESHOLD",
    "DETECTOR_TYPE",
    "OPTIONS",
    "WINDOW_CHARS",
    "WINDOW_OVERLAP",
    "TokenEntity",
    "TokenPiiDetector",
    "TokenSpan",
    "aggregate_simple",
    "build_token_pii_detector",
    "check_options",
    "resolve_local_model",
    "resolved_options",
]

DETECTOR_TYPE = "token-pii"
DEFAULT_MODEL = "Wismut/nym-pii-multilingual"
DEFAULT_REVISION = "0ed0242d67a30ca6a83e5f118506ff1e1daf83ca"
"""Commit of :data:`DEFAULT_MODEL` measured in the study (used when ``revision`` is omitted)."""
DEFAULT_SHA256: dict[str, dict[str, str]] = {
    "onnx": {
        "model_int8.onnx": "07267f6072539bbf3ba67e4653274139fd2219f598befb5c48f237585cf876e3",
        "tokenizer.json": "c299144e68dfec1dc536204a7ae3712710c5c6cade9269a83f5042250d47d8de",
        "config.json": "f283bae16ce8051136612ad081d7cf429530a1a1ac51f85f0a67659f97a6a5dc",
    },
    "transformers": {
        "model.safetensors": "a98a7ec3d7b45eaeab52acfa2c520d35a89698b1d3e1ea5635830b34bd21fa55",
        "config.json": "f283bae16ce8051136612ad081d7cf429530a1a1ac51f85f0a67659f97a6a5dc",
        "tokenizer.json": "e977adcc6faffc532cb774decca6a9e4f44ad6075930d625dee7cb1ac3aa6121",
        "tokenizer_config.json": "14b147f2a4f939d9b12ab36e9633917040dd948fa78ce283b03402e4cf2c9cba",
    },
}
"""SHA-256 of the files of :data:`DEFAULT_MODEL` at :data:`DEFAULT_REVISION`, per backend:
checked when model, revision, subfolder and model_file are all left to their defaults."""
_P, _E, _T, _A = "personne", "email", "telephone", "adresse"
_I, _S, _C, _D = "iban", "numero_securite_sociale", "carte_bancaire", "numero_identite"
DEFAULT_LABELS: Mapping[str, str] = MappingProxyType(
    {
        "GIVEN_NAME": _P,
        "SURNAME": _P,
        "EMAIL": _E,
        "PHONE": _T,
        "FAX_NUMBER": _T,
        "STREET_ADDRESS": _A,
        "STREET_NAME": _A,
        "BUILDING_NUMBER": _A,
        "ZIP_CODE": _A,
        "SECONDARY_ADDRESS": _A,
        "IBAN": _I,
        "ACCOUNT_NUMBER": _I,
        "SWIFT_BIC": _I,
        "ROUTING_NUMBER": _I,
        "SSN": _S,
        "CREDIT_DEBIT_CARD": _C,
        "CVV": _C,
        "DRIVERS_LICENSE": _D,
        "PASSPORT": _D,
        "TAX_ID": _D,
        "GOVERNMENT_ID": _D,
        "LICENSE_PLATE": _D,
    }
)
"""Types of :data:`DEFAULT_MODEL` → our categories (the 8 of ``gliner-entities``); its
other types (city, date, company, age...) are ignored."""
DEFAULT_THRESHOLD = 0.5
DEFAULT_MIN_PERSON_WORDS = 1
DEFAULT_FLAG: tuple[str, ...] = (_P,)
DEFAULT_PERSON_LABEL = _P
BACKENDS = ("onnx", "transformers")
WINDOW_CHARS = 2000
"""Longest text read in one model pass (characters); longer texts are read in windows."""
WINDOW_OVERLAP = 200
"""Characters shared by two consecutive windows: an entity shorter than this is read whole."""
_SPACES = " \n\t\r"
_ONNX_FILES = ("config.json", "tokenizer.json")
_TRANSFORMERS_FILES = (
    "config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "model.safetensors",
)
_EXTRAS = {
    "onnx": ("token-pii", ("onnxruntime", "tokenizers", "numpy"), "onnxruntime, tokenizers, numpy"),
    "transformers": ("token-pii-torch", ("transformers", "torch"), "transformers, PyTorch"),
}
OPTIONS = frozenset(
    {
        "model",
        "revision",
        "backend",
        "subfolder",
        "model_file",
        "sha256",
        "threshold",
        "min_person_words",
        "flag",
        "labels",
        "person_label",
        "threads",
    }
)


class TokenSpan(NamedTuple):
    """A decoded group of tokens: model label (without ``B-``/``I-``), offsets, score."""

    label: str
    start: int
    end: int
    score: float


def _tag(label: str) -> tuple[str, str]:
    """``("B", type)`` or ``("I", type)``; a label without prefix continues (like ``I-``)."""
    if label.startswith(("B-", "I-")):
        return label[0], label[2:]
    return "I", label


def _best(logits: Sequence[float]) -> tuple[int, float]:
    """Argmax and its softmax probability (numerically stable)."""
    top = max(logits)
    index = list(logits).index(top)
    return index, 1.0 / sum(math.exp(value - top) for value in logits)


def aggregate_simple(
    text: str,
    offsets: Sequence[tuple[int, int]],
    special: Sequence[int],
    logits: Sequence[Sequence[float]],
    id2label: Mapping[int, str],
) -> list[TokenSpan]:
    """Decode token logits like transformers' ``aggregation_strategy="simple"``.

    Per-token argmax (special tokens skipped); consecutive tokens are grouped while their
    type is the same and the tag is not ``B-``; a group's score is the mean of its tokens'
    probabilities; ``O`` groups are dropped. ``text`` is accepted for symmetry with the
    offsets (spans are ``text[start:end]``).
    """
    del text  # offsets index into it; kept in the signature for readability of callers
    if not len(offsets) == len(special) == len(logits):
        raise ValueError("offsets, special and logits must have the same length")
    groups: list[list[tuple[str, float, tuple[int, int]]]] = []
    for offset, is_special, row in zip(offsets, special, logits, strict=True):
        if is_special:
            continue
        index, score = _best(row)
        bi, kind = _tag(id2label[index])
        if groups and kind == groups[-1][-1][0] and bi != "B":
            groups[-1].append((kind, score, (int(offset[0]), int(offset[1]))))
        else:
            groups.append([(kind, score, (int(offset[0]), int(offset[1])))])
    return [
        TokenSpan(
            group[0][0],
            group[0][2][0],
            group[-1][2][1],
            sum(item[1] for item in group) / len(group),
        )
        for group in groups
        if group[0][0] != "O"
    ]


class TokenEntity(NamedTuple):
    """An entity found by the model.

    Its label, our category (``None``: unmapped), text, offsets in the (normalized) text
    and score.
    """

    label: str
    category: str | None
    text: str
    start: int
    end: int
    score: float


def _where(name: str) -> str:
    return f"detectors.{name}" if name else DETECTOR_TYPE


class TokenPiiDetector:
    """``text -> bool``: the built-in ``pii`` rules OR a token-classification model.

    See the module for the measured defaults.

    Args:
        model: Hugging Face repository or local directory (default
            :data:`DEFAULT_MODEL`). A Hub id ``org/model`` is never shadowed by a directory
            of the current directory (0.8.1, contract S8-2): see
            :func:`resolve_local_model`.
        revision: Hugging Face revision; a full commit pins the files, otherwise
            ``doctor`` warns. Default: :data:`DEFAULT_REVISION` for the default model.
        backend: ``"onnx"`` (default: onnxruntime, no PyTorch) or ``"transformers"``.
        subfolder: folder of the files in the repository (default ``"int8"`` for the
            default model with ``onnx``, otherwise the root).
        model_file: ONNX file (``onnx`` only; default ``model_int8.onnx`` for the default
            model, otherwise ``model.onnx``). ``transformers`` reads ``model.safetensors``
            only (never a pickled ``.bin``).
        sha256: ``{file: sha256}`` checked before anything is loaded (``ConfigError`` on
            mismatch). Default: :data:`DEFAULT_SHA256` for the default model, files and
            revision; ``{}``: no check.
        threshold: minimum score of an entity, in ]0, 1].
        min_person_words: words required for the persons of a text (≥ 1), counted over
            all its ``person_label`` entities (the model tags first name and surname
            separately).
        flag: categories that raise the flag (default: ``personne`` only).
        labels: model types (without ``B-``/``I-``) → our categories; required for a
            model other than the default one.
        person_label: category filtered by ``min_person_words`` (``None``: no filter).
        threads: onnxruntime intra-op threads, or ``torch.set_num_threads``
            (process-wide); ``None``: library default.
        shared: share the loaded model with the other detectors of the same model.
        name: detector name, used in error messages.
        base_dir: folder a relative ``model`` path is resolved from (the configuration
            folder, 0.8.1).
    """

    thread_safe: ClassVar[bool] = True
    """Inference on the shared model is serialized by its lock."""

    def __init__(
        self,
        *,
        model: str = DEFAULT_MODEL,
        revision: str | None = None,
        backend: str = "onnx",
        subfolder: str | None = None,
        model_file: str | None = None,
        sha256: Mapping[str, str] | None = None,
        threshold: float = DEFAULT_THRESHOLD,
        min_person_words: int = DEFAULT_MIN_PERSON_WORDS,
        flag: Sequence[str] = DEFAULT_FLAG,
        labels: Mapping[str, str] | None = None,
        person_label: str | None = DEFAULT_PERSON_LABEL,
        threads: int | None = None,
        shared: bool = True,
        name: str = "",
        base_dir: Path | None = None,
    ) -> None:
        where = _where(name)
        settings = _validated(
            where,
            model=model,
            revision=revision,
            backend=backend,
            subfolder=subfolder,
            model_file=model_file,
            sha256=sha256,
            threshold=threshold,
            min_person_words=min_person_words,
            flag=flag,
            labels=labels,
            person_label=person_label,
            threads=threads,
        )
        self.model: str = settings["model"]
        self.revision: str | None = settings["revision"]
        self.backend: str = settings["backend"]
        self.subfolder: str = settings["subfolder"]
        self.model_file: str = settings["model_file"]
        self.sha256: dict[str, str] = settings["sha256"]
        self.threshold: float = settings["threshold"]
        self.min_person_words: int = settings["min_person_words"]
        self.flag: tuple[str, ...] = settings["flag"]
        self.labels: dict[str, str] = settings["labels"]
        self.person_label: str | None = settings["person_label"]
        self.threads: int | None = settings["threads"]
        self._where = where
        self.local_directory = resolve_local_model(self.model, base_dir, where)
        """Resolved local model directory, ``None`` for a Hub repository (0.8.1)."""
        local = self.local_directory is not None
        self.supply_chain_warning = warn_supply_chain(
            None if local else _hub_pin_warning(self.model, self.revision, where)
        )
        """Unpinned model warning, listed by ``verify()`` (strict mode: ``ConfigError``)."""
        modules = _import_extra(self.backend, where, hub=not local)
        self._shared = _shared_model(
            (
                DETECTOR_TYPE,
                self.backend,
                str(self.local_directory or self.model),
                self.revision or "",
                self.subfolder,
                self.model_file,
                repr(sorted(self.sha256.items())),
                f"threads={self.threads}",
            ),
            lambda: self._load(modules, local),
            shared,
        )

    def _files(self) -> tuple[str, ...]:
        """Files read, configuration first (the order of the error messages)."""
        if self.backend == "onnx":
            return (*_ONNX_FILES, self.model_file)
        return _TRANSFORMERS_FILES

    def _load(self, modules: Mapping[str, Any], local: bool) -> _Model:
        directory = (
            _local_files(self.local_directory, self.subfolder, self._files(), self._where)
            if local and self.local_directory is not None
            else _hub_files(modules["huggingface_hub"], self, self._where)
        )
        verify_hashes(directory, self.sha256, f"{self._where}.sha256")
        id2label = _model_labels(directory, self.model, self._where)
        unknown = sorted(set(self.labels) - {_tag(label)[1] for label in id2label.values()})
        if unknown:
            raise ConfigError(
                f"{self._where}.options.labels: {unknown} not produced by the model {self.model} "
                f"(its types: {sorted({_tag(v)[1] for v in id2label.values()} - {'O'})})"
            )
        if self.backend == "onnx":
            return _Model(_onnx_engine(modules, directory, self.model_file, self.threads), id2label)
        return _Model(_transformers_engine(modules, directory, self.threads), id2label)

    def describe(self) -> dict[str, Any]:
        """Description for the provenance."""
        return {
            "type": DETECTOR_TYPE,
            "model": self.model,
            "revision": self.revision,
            "backend": self.backend,
            "subfolder": self.subfolder,
            "model_file": self.model_file,
            "sha256": dict(self.sha256),
            "threshold": self.threshold,
            "min_person_words": self.min_person_words,
            "flag": list(self.flag),
            "labels": dict(self.labels),
            "person_label": self.person_label,
        }

    def __call__(self, text: str) -> bool:
        """True if ``text`` contains personal data (rules first, then the model)."""
        if detect_pii(text):
            return True  # structured identifier: no model pass needed
        return bool(self.entities_found(normalize_for_detection(text)))

    def entities(self, text: str) -> list[TokenEntity]:
        """Every entity of the model scoring ≥ ``threshold`` (mapped or not), no filter."""
        model = self._shared.get()
        found: dict[tuple[str, int, int], TokenEntity] = {}
        for begin, finish in _windows(text):
            chunk = text[begin:finish]
            with self._shared.lock:
                offsets, special, logits = model.engine(chunk)
            for span in aggregate_simple(chunk, offsets, special, logits, model.id2label):
                start, end = begin + span.start, begin + span.end
                if span.score >= self.threshold and (span.label, start, end) not in found:
                    found[span.label, start, end] = TokenEntity(
                        span.label,
                        self.labels.get(span.label),
                        text[start:end].strip(),
                        start,
                        end,
                        span.score,
                    )
        return sorted(found.values(), key=lambda entity: (entity.start, entity.end))

    def entities_found(self, text: str) -> list[tuple[str, str, float]]:
        """Entities that raise the flag: ``(category, text, score)`` (model pass only)."""
        found = [e for e in self.entities(text) if e.category is not None]
        if self.person_label is not None:
            words = sum(len(e.text.split()) for e in found if e.category == self.person_label)
            if words < self.min_person_words:
                found = [e for e in found if e.category != self.person_label]
        return [(str(e.category), e.text, e.score) for e in found if e.category in self.flag]

    def load(self) -> TokenPiiDetector:
        """Load the model now (otherwise: on first use); returns the detector."""
        self._shared.get()
        return self

    @property
    def loaded(self) -> bool:
        """True if the model is already in memory."""
        return self._shared.loaded


def _windows(text: str) -> list[tuple[int, int]]:
    """``(start, end)`` of the windows read by the model.

    At most :data:`WINDOW_CHARS` characters, cut at a space when there is one in the second
    half, overlapping by about :data:`WINDOW_OVERLAP` characters (starting after a space
    when possible).
    """
    size = len(text)
    windows: list[tuple[int, int]] = []
    start = 0
    while True:
        end = min(start + WINDOW_CHARS, size)
        if end < size:
            cut = max(text.rfind(space, start + WINDOW_CHARS // 2, end) for space in _SPACES)
            end = cut if cut > start else end
        windows.append((start, end))
        if end >= size:
            return windows
        nearest = max(end - WINDOW_OVERLAP, start + 1)
        spaces = [i for i in (text.find(space, nearest, end) for space in _SPACES) if i != -1]
        start = min(spaces) + 1 if spaces else nearest


class _Model(NamedTuple):
    engine: Callable[[str], tuple[list[tuple[int, int]], list[int], list[list[float]]]]
    id2label: dict[int, str]


def _import_extra(backend: str, where: str, *, hub: bool) -> dict[str, Any]:
    """The backend's modules (and huggingface_hub for a Hub model), or a clear error."""
    extra, names, content = _EXTRAS[backend]
    modules: dict[str, Any] = {}
    for module in (*names, *(("huggingface_hub",) if hub else ())):
        try:
            modules[module] = importlib.import_module(module)
        except ModuleNotFoundError as exc:
            raise ConfigError(
                f"{where} ({DETECTOR_TYPE}, backend {backend}): module "
                f"{exc.name or module!r} not found; install the extra: "
                f'pip install "petri-decide[{extra}]" ({content}, huggingface_hub)'
            ) from None
    return modules


def _explicit_local(model: str) -> bool:
    """``model`` is written as a path (``./``, ``../``, ``~``, absolute), never a repo id.

    A leading slash or backslash is a path on every OS (on Windows ``/x`` is relative to
    the current drive, not ``is_absolute()``); a Hub repo id never starts so.
    """
    return (
        model in (".", "..")
        or model.startswith(("./", "../", "~", ".\\", "..\\", "/", "\\"))
        or Path(model).is_absolute()
    )


def resolve_local_model(model: str, base_dir: Path | None = None, where: str = "") -> Path | None:
    r"""Local model directory designated by ``model``; ``None``: a Hub repository.

    0.8.1 (external audit of 0.8.0, the contract S8-2 of ``strands-decider``): the model
    was looked for in the current directory, so a folder ``./org/model`` replaced the Hub
    repository ``org/model`` silently, also in strict mode. Now a relative path is resolved
    from the configuration folder ``base_dir``, never from the current directory, unless
    written ``./`` or ``../`` in Python (``base_dir=None``). A path written explicitly
    (``./``, ``../``, ``~``, absolute, ``\``) that is not a directory is a
    :class:`ConfigError`: no fallback on a Hub repository of the same name. The default
    model is always the Hub one.
    """
    if model == DEFAULT_MODEL:
        return None
    explicit = _explicit_local(model)
    path = Path(model).expanduser()
    if not path.is_absolute():
        if base_dir is None and not explicit:
            return None
        path = (base_dir if base_dir is not None else Path.cwd()) / path
    if path.is_dir():
        return path.resolve()
    if explicit:
        raise ConfigError(
            f"{where or DETECTOR_TYPE}.model: local directory not found: {model} (looked for "
            f"{path}); a path written ./, ../, ~ or absolute is never downloaded from the Hub"
        )
    return None


def _hub_pin_warning(model: str, revision: str | None, where: str) -> str | None:
    """Warning for a Hub model not pinned by a full commit (no look in the cwd, 0.8.1)."""
    if is_pinned_revision(revision):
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


def _local_files(directory: Path, subfolder: str, files: Sequence[str], where: str) -> Path:
    directory = directory / subfolder
    missing = [name for name in files if not (directory / name).is_file()]
    if missing:
        raise ConfigError(
            f"{where}: {', '.join(missing)} not found in {directory}: " + _format_hint(directory)
        )
    return directory


def _format_hint(directory: Path | None) -> str:
    """Why the files are not there: GLiNER export, or not a token-classification export."""
    if directory is not None and (directory / "gliner_config.json").is_file():
        return (
            "this is a GLiNER (v1) model (gliner_config.json), not a token-classification "
            "model; token-pii reads config.json + tokenizer.json + model weights"
        )
    return (
        "not a token-classification export (expected config.json with id2label, "
        "tokenizer.json and the model file; check model, subfolder and model_file)"
    )


def _hub_files(hub: Any, detector: TokenPiiDetector, where: str) -> Path:
    paths: list[Path] = []
    for name in detector._files():
        filename = str(PurePosixPath(detector.subfolder) / name) if detector.subfolder else name
        try:
            paths.append(
                Path(
                    hub.hf_hub_download(
                        repo_id=detector.model, filename=filename, revision=detector.revision
                    )
                )
            )
        except Exception as exc:  # noqa: BLE001 (network, 404, offline cache: same advice)
            raise ConfigError(
                f"{where}: cannot get {filename} from {detector.model} at revision "
                f"{detector.revision}: {type(exc).__name__}: {str(exc).splitlines()[0][:200]}; "
                + _format_hint(None)
            ) from None
    return paths[0].parent


def _model_labels(directory: Path, model: str, where: str) -> dict[int, str]:
    """``id2label`` of a BIO token-classification ``config.json``, or a clear error."""
    try:
        config = json.loads((directory / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"{where}: unreadable config.json of {model} ({exc})") from None
    architectures = config.get("architectures") if isinstance(config, Mapping) else None
    id2label = config.get("id2label") if isinstance(config, Mapping) else None
    if (
        not isinstance(architectures, list)
        or not any(str(a).endswith("ForTokenClassification") for a in architectures)
        or not isinstance(id2label, Mapping)
        or "O" not in id2label.values()
    ):
        raise ConfigError(
            f"{where}: {model} is not a token-classification model (architectures "
            f"{architectures!r}, BIO id2label required); for GLiNER2 use gliner-entities, "
            "for another format write a custom detector (class: 'module:Class')"
        )
    return {int(index): str(label) for index, label in id2label.items()}


def _onnx_engine(
    modules: Mapping[str, Any], directory: Path, model_file: str, threads: int | None
) -> Callable[[str], tuple[list[tuple[int, int]], list[int], list[list[float]]]]:
    tokenizer = modules["tokenizers"].Tokenizer.from_file(str(directory / "tokenizer.json"))
    tokenizer.no_truncation()  # windows of WINDOW_CHARS: nothing is cut silently
    tokenizer.no_padding()
    ort, numpy = modules["onnxruntime"], modules["numpy"]
    options = ort.SessionOptions()
    if threads is not None:
        options.intra_op_num_threads = threads
    session = ort.InferenceSession(
        str(directory / model_file), sess_options=options, providers=["CPUExecutionProvider"]
    )

    def engine(text: str) -> tuple[list[tuple[int, int]], list[int], list[list[float]]]:
        encoding = tokenizer.encode(text)
        feeds = {
            "input_ids": numpy.array([encoding.ids], dtype=numpy.int64),
            "attention_mask": numpy.array([encoding.attention_mask], dtype=numpy.int64),
        }
        logits = session.run(["logits"], feeds)[0][0]
        rows = logits.tolist() if hasattr(logits, "tolist") else logits
        return list(encoding.offsets), list(encoding.special_tokens_mask), rows

    return engine


def _transformers_engine(
    modules: Mapping[str, Any], directory: Path, threads: int | None
) -> Callable[[str], tuple[list[tuple[int, int]], list[int], list[list[float]]]]:
    transformers, torch = modules["transformers"], modules["torch"]
    if threads is not None:
        torch.set_num_threads(threads)
    # Loaded from the directory fetched at the pinned revision: nothing else is downloaded
    # (gliner2 2.2.0 let its tokenizer follow the main branch), weights from safetensors
    # only (no pickle), no code from the repository.
    tokenizer = transformers.AutoTokenizer.from_pretrained(str(directory), local_files_only=True)
    model = transformers.AutoModelForTokenClassification.from_pretrained(
        str(directory), local_files_only=True, use_safetensors=True, trust_remote_code=False
    ).eval()

    def engine(text: str) -> tuple[list[tuple[int, int]], list[int], list[list[float]]]:
        encoding = tokenizer(text, return_offsets_mapping=True, return_special_tokens_mask=True)
        with torch.inference_mode():
            output = model(
                input_ids=torch.tensor([encoding["input_ids"]]),
                attention_mask=torch.tensor([encoding["attention_mask"]]),
            )
        offsets = [(int(start), int(end)) for start, end in encoding["offset_mapping"]]
        return offsets, list(encoding["special_tokens_mask"]), output.logits[0].tolist()

    return engine


def _validated(where: str, **options: Any) -> dict[str, Any]:
    """Checked options (no import, no file read): shared by the loader and the constructor."""
    at = f"{where}.options"
    backend = options.get("backend", "onnx")
    if backend not in BACKENDS:
        raise ConfigError(f"{at}.backend: 'onnx' or 'transformers' expected, got {backend!r}")
    model = options.get("model", DEFAULT_MODEL)
    if not isinstance(model, str) or not model:
        raise ConfigError(f"{at}.model: non-empty text expected")
    default = model == DEFAULT_MODEL
    revision = check_revision(options.get("revision"), at)
    subfolder = options.get("subfolder")
    model_file = options.get("model_file")
    # The default hashes also apply to the default commit written explicitly (0.8.0
    # review S8-3: they were silently dropped).
    preset = (
        default
        and revision in (None, DEFAULT_REVISION)
        and subfolder is None
        and model_file is None
    )
    if subfolder is None:
        subfolder = "int8" if default and backend == "onnx" else ""
    _subfolder(subfolder, at)
    model_file = _model_file(model_file, backend, default, at)
    files = (*_ONNX_FILES, model_file) if backend == "onnx" else _TRANSFORMERS_FILES
    sha256 = options.get("sha256")
    hashes = (
        dict(DEFAULT_SHA256[backend])
        if sha256 is None and preset
        else check_hashes(sha256, files, at)
    )
    labels = options.get("labels")
    if labels is None and not default:
        raise ConfigError(
            f"{at}.labels: required for a model other than {DEFAULT_MODEL} "
            "({model type: our category}, types without B-/I- prefix)"
        )
    checked = _labels(DEFAULT_LABELS if labels is None else labels, at)
    categories = set(checked.values())
    person_label = options.get("person_label", DEFAULT_PERSON_LABEL)
    if person_label is not None and person_label not in categories:
        raise ConfigError(
            f"{at}.person_label: {person_label!r} is not a category of labels "
            f"{sorted(categories)} (null: no word filter)"
        )
    threads = options.get("threads")
    return {
        "model": model,
        "revision": DEFAULT_REVISION if default and revision is None else revision,
        "backend": backend,
        "subfolder": subfolder,
        "model_file": model_file,
        "sha256": hashes,
        "threshold": _threshold(options.get("threshold", DEFAULT_THRESHOLD), at),
        "min_person_words": _positive(
            options.get("min_person_words", DEFAULT_MIN_PERSON_WORDS), f"{at}.min_person_words"
        ),
        "flag": _flag(options.get("flag", DEFAULT_FLAG), categories, at),
        "labels": checked,
        "person_label": person_label,
        "threads": None if threads is None else _positive(threads, f"{at}.threads"),
    }


def _subfolder(value: Any, at: str) -> None:
    path = PurePosixPath(value) if isinstance(value, str) else None
    if path is None or path.is_absolute() or ".." in path.parts or "\\" in str(value):
        raise ConfigError(f"{at}.subfolder: relative path without '..' expected, got {value!r}")


def _model_file(value: Any, backend: str, default: bool, at: str) -> str:
    if backend == "transformers":
        if value is not None:
            raise ConfigError(
                f"{at}.model_file: onnx backend only (transformers reads model.safetensors)"
            )
        return "model.safetensors"
    if value is None:
        return "model_int8.onnx" if default else "model.onnx"
    name = value if isinstance(value, str) else ""
    if not name or "\\" in name or name != PurePosixPath(name).name:
        raise ConfigError(f"{at}.model_file: file name expected, got {value!r}")
    if not name.endswith(".onnx"):
        raise ConfigError(f"{at}.model_file: .onnx file expected, got {value!r}")
    return name


def _labels(value: Any, at: str) -> dict[str, str]:
    if not isinstance(value, Mapping) or not value:
        raise ConfigError(f"{at}.labels: non-empty mapping {{model type: category}} expected")
    labels: dict[str, str] = {}
    for label, category in value.items():
        if not isinstance(label, str) or not label.strip():
            raise ConfigError(f"{at}.labels: model labels are non-empty texts")
        if label.startswith(("B-", "I-")):
            raise ConfigError(
                f"{at}.labels: {label!r}: give the model type without its B-/I- prefix"
            )
        if not isinstance(category, str) or not category.strip():
            raise ConfigError(f"{at}.labels.{label}: category text expected")
        labels[label] = category
    return labels


def _flag(value: Any, categories: set[str], at: str) -> tuple[str, ...]:
    if isinstance(value, str) or not isinstance(value, Sequence) or not value:
        raise ConfigError(f"{at}.flag: non-empty list of categories expected")
    for category in value:
        if category not in categories:
            raise ConfigError(
                f"{at}.flag: {category!r} is not a category of labels {sorted(categories)}"
            )
    return tuple(value)


def _threshold(value: Any, at: str) -> float:
    is_number = isinstance(value, int | float) and not isinstance(value, bool)
    if not is_number or not math.isfinite(value) or not 0.0 < value <= 1.0:
        raise ConfigError(f"{at}.threshold: a number in ]0, 1] is expected")
    return float(value)


def _positive(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConfigError(f"{where}: positive integer expected, got {value!r}")
    return value


def check_options(name: str, options: Mapping[str, Any]) -> None:
    """Validate ``{type: token-pii}`` options at load time (no model, no import)."""
    unknown = sorted(set(options) - OPTIONS)
    if unknown:
        raise ConfigError(
            f"detectors.{name}.options: unknown key(s) {unknown} (allowed: {sorted(OPTIONS)})"
        )
    _validated(_where(name), **dict(options))


def resolved_options(name: str, options: Mapping[str, Any]) -> dict[str, Any]:
    """Effective options of a declared ``token-pii`` detector, defaults applied (doctor)."""
    check_options(name, options)
    return _validated(_where(name), **dict(options))


def build_token_pii_detector(
    name: str, options: Mapping[str, Any], base_dir: Path | None = None
) -> TokenPiiDetector:
    """Detector declared as ``{type: token-pii, options: {...}}``.

    A relative ``model`` path is resolved from ``base_dir``, the configuration folder.
    """
    check_options(name, options)
    return TokenPiiDetector(name=name, base_dir=base_dir, **dict(options))
