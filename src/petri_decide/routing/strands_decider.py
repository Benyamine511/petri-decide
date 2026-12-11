"""``strands-decider`` router: Strands Decider 2B as the local decision router (0.8.0).

Strands Decider (strands-labs, Apache-2.0, https://github.com/strands-labs/strands-decider)
is a *decision model*: the torso of ``Qwen/Qwen3.5-2B-Base`` with a LoRA adapter, its
language-model head replaced by a pointer head that scores the options of a typed
question. It generates no text: for a ``choice`` question it returns one calibrated
probability per option, which is exactly what the decision gate reads (``tau``,
conformal calibration). It replaces GLiNER2 as the recommended local model router; the
``gliner`` and ``gliner-onnx`` routers remain, as legacy.

Each request becomes one ``choice`` question::

    state        = the text of the request
    instructions = the point's instruction (or ``default_instruction``)
    criteria     = {label name: label description, or None for a bare label}

and the router returns the ``probabilities`` of the answer, one per label.

**Supply chain.** The default checkpoint is pinned by commit (:data:`DEFAULT_REVISION`)
and by the SHA-256 of its files (:data:`DEFAULT_SHA256`, the values of the release's
``MANIFEST.sha256``); the base model weights are pinned too (:data:`BASE_REVISION`,
:data:`DEFAULT_BASE_SHA256`). Every hash is checked **before** anything is loaded. A
download never fetches pickle files (``*.pt``, ``*.bin``, ``*.pkl``...), and a
checkpoint holding one is refused: the ``strands_decider`` package would otherwise fall
back to ``slot_head.pt``, and PEFT to ``adapter_model.bin``. No remote code is executed
(the package never passes ``trust_remote_code``). A Hub model that is not pinned by a full
commit emits :class:`~petri_decide.errors.SupplyChainWarning` (``ConfigError`` with
``PETRI_DECIDE_STRICT_SUPPLY_CHAIN=1``), as does a checkpoint whose base model revision is
not pinned.

Requires the extra: ``pip install "petri-decide[strands-decider]"`` (PyTorch,
transformers, PEFT through the ``strands-decider`` package; on a machine without GPU, install
the CPU build of PyTorch first to avoid the CUDA wheels).
"""

from __future__ import annotations

import contextlib
import importlib
import json
import math
import numbers
import re
import sys
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar

from ..errors import ConfigError, ContractViolation
from .gliner import (
    check_revision,
    is_pinned_revision,
    unpinned_model_warning,
    verify_hashes,
    warn_supply_chain,
)
from .labels import LabelSpec

__all__ = [
    "BASE_MODEL",
    "BASE_REVISION",
    "DEFAULT_BASE_SHA256",
    "DEFAULT_INSTRUCTION",
    "DEFAULT_MODEL",
    "DEFAULT_REVISION",
    "DEFAULT_SHA256",
    "OPTIONS",
    "ROUTER_TYPE",
    "StrandsDeciderRouter",
    "clear_shared_models",
    "resolve_local_model",
]

ROUTER_TYPE = "strands-decider"
DEFAULT_MODEL = "StrandsAgents/strands-decider-2B-qwen3.5-v1-2610"
"""Strands Decider 2B, first release on Qwen3.5 (October 2026), Apache-2.0."""
DEFAULT_REVISION = "4d27d8d7edcfd6616806c8684e20e2673684e283"
"""Commit of :data:`DEFAULT_MODEL` (Hugging Face, checked on 2026-12-11)."""
DEFAULT_SHA256: Mapping[str, str] = {
    "head.safetensors": "ace56742545b505e6fae34ada85c8edbeedb23ba8974d8680aebe0380d6083a1",
    "lora/adapter_model.safetensors": (
        "ae1d0cd1ac3edec6df0a519a3ad18f1c382099032d493f8f98c96a80cfebb4c7"
    ),
    "lora/adapter_config.json": "0ced130cefbad13b092425de87680347ce01d09c833cf8e3870e8156db18ffcc",
    "strands_decider_config.json": (
        "1d9625055e88c254d50089116992d08b0567286c9d6fcefb3c025922058ee65a"
    ),
    "provenance.json": "8713fedb4e67fb6c60f41dc73c937635377506671e09978f92a2d447ac5264bd",
    "tokenizer.json": "a2cdd2e108566b09079afa8d266e9e65e7c280f27b771218237a06de5ba9cd86",
    "tokenizer_config.json": "8671bed7c852ce9e661be94f179a7b4ffd091c2a65aea0363e5501c20318ee45",
    "chat_template.jinja": "273d8e0e683b885071fb17e08d71e5f2a5ddfb5309756181681de4f5a1822d80",
}
"""SHA-256 of the files of :data:`DEFAULT_MODEL` at :data:`DEFAULT_REVISION`: the values of
the release's ``MANIFEST.sha256``, matched by the downloaded files (2026-12-11)."""
BASE_MODEL = "Qwen/Qwen3.5-2B-Base"
BASE_REVISION = "b1485b2fa6dfa1287294f269f5fb618e03d52d7c"
"""Base model commit named by the checkpoint's ``provenance.json``."""
DEFAULT_BASE_SHA256: Mapping[str, str] = {
    "config.json": "ed1c1723241f23f7f4e23430759cbd7dcfb4103cbdfe052bfe7626b57c2615b4",
    "model.safetensors.index.json": (
        "74d2ddfe79f10f35b27b498632f02b97b60dd9ec39b35d7c5a890c399284e319"
    ),
    "model.safetensors-00001-of-00001.safetensors": (
        "928acbf11878c32185bbd863514d191769285065ab9ea14fbfe431303f5fdf2d"
    ),
}
"""SHA-256 of the base model files the torso loads, at :data:`BASE_REVISION` (the weights:
the Hub's LFS hash; the two JSON files: measured on the pinned commit, 2026-12-11)."""
DEFAULT_INSTRUCTION = "Which of these options best describes the request?"
OPTIONS = frozenset(
    {
        "type",
        "model",
        "revision",
        "sha256",
        "base_sha256",
        "device",
        "threads",
        "default_instruction",
    }
)
_QUESTION = "route"
_PICKLES = ("*.pt", "*.pth", "*.bin", "*.pkl", "*.pickle", "*.ckpt", "*.joblib")
_IGNORED = ("eval/*", "training/*", "*.md", *_PICKLES)
_REQUIRED = ("head.safetensors", "lora/adapter_model.safetensors")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SAFE_FILE = re.compile(r"^(?!/)(?!.*(?:^|/)\.\.(?:/|$))[\w.\-/]+$")
_MIN_LABELS = 2
_ROUNDING = 5e-5  # strands-decider rounds each probability to 4 decimals (half a unit)


class _Shared:
    """An engine loaded once, on demand, and serialized (thread-safe).

    A failed load is remembered (0.8.1): ``failure`` holds the type and the message of the
    error (not the exception: its traceback would keep frames alive), so the next requests
    fail at once instead of downloading or hashing the model again. The slot is dropped by
    :func:`clear_shared_models`, which forgets the failure with it.
    """

    def __init__(self) -> None:
        self.value: Any = None
        self.failure: tuple[type[Exception], str] | None = None
        self.load_lock = threading.Lock()
        self.lock = threading.Lock()


_SHARED: dict[tuple[str, ...], _Shared] = {}
_SHARED_LOCK = threading.Lock()


def clear_shared_models() -> None:
    """Forget the shared Strands Decider engines (they are reloaded on next use).

    The engines are dropped even if a router still uses them (0.8.0 review RC-08: the 2B
    model weighs about 10 GB of RAM), so the memory is freed once the calls in progress end.
    Remembered load failures are forgotten too. A router never keeps a slot of its own:
    it looks its slot up in the shared cache on each use (0.8.1), so a router created
    before a clear and used after it reloads into the cache, where the next clear (the
    second, the Nth) finds and frees that copy. ``shared=False`` routers keep their own
    engine, which this function does not touch.
    """
    with _SHARED_LOCK:
        entries = list(_SHARED.values())
        _SHARED.clear()
    for entry in entries:
        with entry.load_lock:
            entry.value = None
            entry.failure = None


_TOKEN = re.compile(r"\b(?:hf|sk|ghp|gho)_[A-Za-z0-9_\-]{8,}")


def _one_line(exc: BaseException, limit: int = 200) -> str:
    """First line of an error message, without anything that looks like an access token."""
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    return _TOKEN.sub("<token>", text)[:limit]


def _announce_failure(model: str, exc: Exception) -> None:
    """One line on stderr when the model cannot be loaded (0.8.1; once per failed slot)."""
    stream = sys.stderr
    if stream is None:  # pythonw, closed standard streams
        return
    message = (
        f"petri-decide: warning: {ROUTER_TYPE}: the model {model} could not be loaded "
        f"({type(exc).__name__}: {_one_line(exc)}); every request routed by it ends on "
        "router_error (fallback, human review) and the load is not retried; diagnose with "
        "'petri-decide doctor --load-models'"
    )
    with contextlib.suppress(OSError, ValueError):  # closed stream: the error is raised anyway
        print(message, file=stream, flush=True)


def _explicit_local(model: str) -> bool:
    """``model`` is written as a path (``./``, ``../``, ``~``, absolute), never a repo id.

    A leading slash or backslash is a path on every OS (on Windows ``/x`` is not
    ``is_absolute()``, it is relative to the current drive); a Hub repo id never starts so.
    """
    return (
        model in (".", "..")
        or model.startswith(("./", "../", "~", ".\\", "..\\", "/", "\\"))
        or Path(model).is_absolute()
    )


def resolve_local_model(model: str, base_dir: Path | None = None) -> Path | None:
    """Local checkpoint directory designated by ``model``; ``None``: a Hub repository.

    0.8.0 reviews (RevueCode RC-02, SecOps S8-2): a relative path is resolved from the
    configuration folder ``base_dir`` (as ``export_dir`` of ``gliner-onnx``), never from
    the current directory, unless written ``./`` or ``../`` in Python (``base_dir=None``).
    A path written explicitly (``./``, ``../``, ``~``, absolute) that is not a directory
    is a :class:`ConfigError`: no fallback on a Hub repository of the same name. The
    default model is always the Hub one.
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
            f"{ROUTER_TYPE}.model: local directory not found: {model} (looked for {path}); "
            "a path written ./, ../, ~ or absolute is never downloaded from the Hub"
        )
    return None


def _hub_pin_warning(model: str, revision: str | None, where: str) -> str | None:
    """Warning for an unpinned Hub model.

    The check of ``unpinned_model_warning`` without its look in the current directory:
    a directory there does not stand for the repository (0.8.0 review S8-2).
    """
    if is_pinned_revision(revision):
        return None
    if revision is None:
        return (
            f"{where}: model {model} without revision: a new upload of the repository "
            "changes the model silently; pin it: revision: <40-character commit>"
        )
    return unpinned_model_warning(model, revision, where) or (
        f"{where}: model {model} at revision {revision!r}, a branch or tag that can move; "
        "pin it: revision: <40-character commit>"
    )


def _hashes(value: Any, where: str) -> dict[str, str]:
    """``{relative file: sha256}``, validated without reading any file."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ConfigError(f"{where}: mapping {{file: sha256}} expected")
    checked: dict[str, str] = {}
    for name, digest in value.items():
        if not isinstance(name, str) or not _SAFE_FILE.match(name):
            raise ConfigError(f"{where}: invalid file name {name!r} (relative path expected)")
        if not isinstance(digest, str) or not _SHA256.match(digest.lower()):
            raise ConfigError(f"{where}.{name}: 64 hexadecimal characters expected (sha256sum)")
        checked[name] = digest.lower()
    return checked


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{where}: text expected")
    return value


class StrandsDeciderRouter:
    """Strands Decider (a decision model) through ``strands_decider.infer``.

    Args:
        model: Hugging Face repository or local directory of a Strands Decider checkpoint
            (default :data:`DEFAULT_MODEL`).
        revision: commit of a Hub ``model``; the default model gets :data:`DEFAULT_REVISION`.
            Only a full commit (40 hexadecimal characters) pins it.
        sha256: ``{file: sha256}`` checked before loading; the default model at its default
            revision gets :data:`DEFAULT_SHA256`.
        base_sha256: ``{file: sha256}`` of the base model at the revision named by the
            checkpoint, checked before loading (default model: :data:`DEFAULT_BASE_SHA256`;
            ``{}``: not checked).
        device: ``"cpu"`` (default), ``"cuda"`` or ``"mps"``.
        threads: PyTorch threads (``torch.set_num_threads``, process-wide); ``None``:
            unchanged.
        default_instruction: question sent when the point has no instruction.
        shared: share the loaded engine with the routers of the same checkpoint.
        base_dir: folder a relative ``model`` path is resolved from (the configuration
            folder; see :func:`resolve_local_model`).

    Without the sha256 of the weights (``head.safetensors``, the adapter) or of the base
    model, a :class:`~petri_decide.errors.SupplyChainWarning` is emitted (``ConfigError``
    in strict mode, 0.8.0 reviews S8-2).
    """

    thread_safe: ClassVar[bool] = True
    """The engine is serialized internally: the gates add no lock."""

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        revision: str | None = None,
        sha256: Mapping[str, str] | None = None,
        base_sha256: Mapping[str, str] | None = None,
        device: str = "cpu",
        threads: int | None = None,
        default_instruction: str = DEFAULT_INSTRUCTION,
        shared: bool = True,
        base_dir: Path | None = None,
    ) -> None:
        where = ROUTER_TYPE
        self.model = _text(model, f"{where}.model")
        self.local_directory = resolve_local_model(self.model, base_dir)
        """Resolved local checkpoint directory, ``None`` for a Hub repository."""
        default = model == DEFAULT_MODEL
        self.revision = check_revision(revision, where) or (DEFAULT_REVISION if default else None)
        pristine = default and self.revision == DEFAULT_REVISION
        self.sha256 = (
            _hashes(sha256, f"{where}.sha256")
            if sha256 is not None
            else (dict(DEFAULT_SHA256) if pristine else {})
        )
        self.base_sha256 = (
            _hashes(base_sha256, f"{where}.base_sha256")
            if base_sha256 is not None
            else (dict(DEFAULT_BASE_SHA256) if pristine else {})
        )
        if device not in ("cpu", "cuda", "mps") and not str(device).startswith("cuda:"):
            raise ConfigError(f"{where}.device: 'cpu', 'cuda' or 'mps' expected, got {device!r}")
        if threads is not None and (
            isinstance(threads, bool) or not isinstance(threads, int) or threads < 1
        ):
            raise ConfigError(f"{where}.threads: positive integer expected")
        self.device = device
        self.threads = threads
        self.default_instruction = _text(default_instruction, f"{where}.default_instruction")
        pin = None if self.local_directory else _hub_pin_warning(self.model, self.revision, where)
        messages = [warn_supply_chain(pin), warn_supply_chain(self._hash_warning(where))]
        self.supply_chain_warning = "; ".join(m for m in messages if m) or None
        """Supply chain warning (unpinned model, files without sha256), listed by
        ``verify()``."""
        self._key: tuple[str, ...] = (
            str(self.local_directory or self.model),
            str(self.revision),
            device,
            repr(sorted(self.sha256.items())),
            repr(sorted(self.base_sha256.items())),
        )
        self._own: _Shared | None = None
        if not shared:
            self._own = _Shared()

    def _hash_warning(self, where: str) -> str | None:
        """Weights or base model not pinned by sha256 (0.8.0 reviews S8-2)."""
        problems = []
        unpinned = [name for name in _REQUIRED if name not in self.sha256]
        if unpinned:
            problems.append(f"{', '.join(unpinned)} without sha256")
        if not self.base_sha256:
            problems.append("base model files without sha256 (base_sha256)")
        if not problems:
            return None
        origin = f"local directory {self.local_directory}" if self.local_directory else "model"
        return (
            f"{where}: {origin} {self.model}: {'; '.join(problems)}: the files loaded are "
            "not verified; pin them: sha256: {file: <sha256>}, base_sha256: {file: <sha256>}"
        )

    # -- loading ------------------------------------------------------------------------

    @property
    def _shared(self) -> _Shared:
        """Slot of the engine: the router's own, or the one of the shared cache.

        The shared slot is looked up on each use, so a :func:`clear_shared_models` is never
        bypassed by a stale reference (0.8.1).
        """
        if self._own is not None:
            return self._own
        with _SHARED_LOCK:
            return _SHARED.setdefault(self._key, _Shared())

    def _engine(self) -> tuple[_Shared, Any]:
        """Slot and engine, loading the model if needed (one slot for the whole call)."""
        slot = self._shared
        if slot.value is None:
            with slot.load_lock:
                if slot.value is None:
                    if slot.failure is not None:  # a failed load is not retried (0.8.1)
                        kind, message = slot.failure
                        raise ConfigError(
                            message
                            if issubclass(kind, ConfigError)
                            else f"{ROUTER_TYPE}: model loading failed earlier "
                            f"({kind.__name__}: {message}); not retried until "
                            "clear_shared_models()"
                        ) from None
                    try:
                        slot.value = self._load()
                    except Exception as exc:
                        slot.failure = (type(exc), _one_line(exc, 500))
                        _announce_failure(self.model, exc)
                        raise
        return slot, slot.value

    def _load(self) -> Any:
        modules = _import_extra()
        hub = modules["huggingface_hub"]
        directory = self._checkpoint(hub)
        _refuse_pickles(directory)
        for name in _REQUIRED:
            if not (directory / name).is_file():
                raise ConfigError(
                    f"{ROUTER_TYPE}: {name} not found in {directory}: a Strands Decider "
                    "checkpoint has its head and adapter in safetensors"
                )
        verify_hashes(directory, self.sha256, f"{ROUTER_TYPE}.sha256")
        base_model, base_revision = _base(directory)
        if not is_pinned_revision(base_revision):
            warn_supply_chain(
                f"{ROUTER_TYPE}: base model {base_model} without a pinned revision in "
                f"{directory.name} (provenance.json): the torso weights can change silently"
            )
        if self.base_sha256:
            base_dir = _download(
                hub,
                base_model,
                revision=base_revision,
                allow_patterns=sorted(self.base_sha256),
            )
            verify_hashes(base_dir, self.base_sha256, f"{ROUTER_TYPE}.base_sha256")
        if self.threads:
            importlib.import_module("torch").set_num_threads(self.threads)
        return modules["infer"].load_engine(str(directory), device=self.device)

    def _checkpoint(self, hub: Any) -> Path:
        if self.local_directory is not None:
            return self.local_directory
        return _download(hub, self.model, revision=self.revision, ignore_patterns=list(_IGNORED))

    def load(self) -> StrandsDeciderRouter:
        """Load the model now (otherwise: on the first call); returns the router."""
        self._engine()
        return self

    @property
    def loaded(self) -> bool:
        """True if the model is already in memory."""
        if self._own is not None:
            return self._own.value is not None
        with _SHARED_LOCK:
            slot = _SHARED.get(self._key)
        return slot is not None and slot.value is not None

    # -- routing ------------------------------------------------------------------------

    def probabilities(
        self, text: str, labels: Sequence[LabelSpec], instruction: str
    ) -> Mapping[str, float]:
        """Probability of each label for ``text`` (one ``choice`` question)."""
        if len(labels) < _MIN_LABELS:
            raise ConfigError(
                f"{ROUTER_TYPE}: at least 2 labels expected (a choice question), got {len(labels)}"
            )
        slot, engine = self._engine()
        question = _import_extra()["schema"].ChoiceQuestion(
            instructions=instruction or self.default_instruction,
            criteria={label.name: label.description or None for label in labels},
        )
        with slot.lock:
            response = engine.ask(text, {_QUESTION: question})
        raw = response.answers[_QUESTION].probabilities
        probabilities = {str(name): _probability(name, value) for name, value in dict(raw).items()}
        total = sum(probabilities.values())
        if 1.0 < total <= 1.0 + _ROUNDING * len(probabilities) + 1e-9:  # 4-decimal rounding
            probabilities = {name: value / total for name, value in probabilities.items()}
        return probabilities

    def _described_base(self) -> tuple[str | None, str | None]:
        """Base model named by the checkpoint, without loading anything (RC-03, S8-5).

        A local checkpoint: read from its files (as the package reads them); the default
        model at its pinned commit: :data:`BASE_MODEL` at :data:`BASE_REVISION`; another
        Hub checkpoint: ``None`` (its base is fixed by its ``model`` and ``revision``).
        """
        if self.local_directory is not None:
            try:
                return _base(self.local_directory)
            except ConfigError:
                return None, None
        if self.model == DEFAULT_MODEL and self.revision == DEFAULT_REVISION:
            return BASE_MODEL, BASE_REVISION
        return None, None

    def describe(self) -> dict[str, Any]:
        """Description for the provenance: everything that changes the probabilities."""
        base_model, base_revision = self._described_base()
        return {
            "type": ROUTER_TYPE,
            "model": self.model,
            "revision": self.revision,
            "sha256": dict(self.sha256),
            "base_model": base_model,
            "base_revision": base_revision,
            "base_sha256": dict(self.base_sha256),
            "device": self.device,
            "default_instruction": self.default_instruction,
        }


def _probability(name: Any, value: Any) -> float:
    """A probability of the package: a real number in [0, 1] (0.8.0 review R8-1).

    A string (``"0.9"``), a boolean, ``None``, ``NaN``, an infinity or a value outside
    [0, 1] breaks the router contract: :class:`ContractViolation` (the gate falls back).
    """
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise ContractViolation(
            f"{ROUTER_TYPE}: probability of {name!r} is a {type(value).__name__}, a number expected"
        )
    number = float(value)
    if not math.isfinite(number) or not 0.0 <= number <= 1.0:
        raise ContractViolation(
            f"{ROUTER_TYPE}: probability of {name!r} is {number!r}, between 0 and 1 expected"
        )
    return number


def _import_extra() -> dict[str, Any]:
    """The modules of the extra, or a clear error naming the install."""
    names = {
        "infer": "strands_decider.infer",
        "schema": "strands_decider.schema",
        "huggingface_hub": "huggingface_hub",
    }
    modules: dict[str, Any] = {}
    try:
        for key, name in names.items():
            modules[key] = importlib.import_module(name)
    except ImportError as exc:
        missing = getattr(exc, "name", None) or str(exc)
        raise ConfigError(
            f"router {ROUTER_TYPE}: module {missing!r} not found; install the extra: "
            'pip install "petri-decide[strands-decider]" (strands-decider: PyTorch, '
            "transformers, PEFT; huggingface_hub)"
        ) from None
    return modules


def _download(hub: Any, repo_id: str, **options: Any) -> Path:
    try:
        return Path(hub.snapshot_download(repo_id, **options))
    except Exception as exc:  # noqa: BLE001 (network, 404, offline cache: same advice)
        first = str(exc).splitlines()[0][:200] if str(exc) else ""
        raise ConfigError(
            f"{ROUTER_TYPE}: cannot get {repo_id} at revision {options.get('revision')}: "
            f"{type(exc).__name__}: {first}"
        ) from None


def _refuse_pickles(directory: Path) -> None:
    """No pickle anywhere in the checkpoint (``slot_head.pt``, ``adapter_model.bin``...)."""
    found = sorted(
        str(path.relative_to(directory))
        for pattern in _PICKLES
        for path in directory.rglob(pattern)
        if path.is_file()
    )
    if found:
        raise ConfigError(
            f"{ROUTER_TYPE}: pickle file(s) {found} in {directory}: refused (a pickle can "
            "execute code when loaded); a Strands Decider checkpoint is safetensors only"
        )


def _base(directory: Path) -> tuple[str, str | None]:
    """Base model and revision the package will load (its own reading order)."""
    config: dict[str, Any] = {}
    for name in ("strands_decider_config.json", "hobson_config.json"):
        path = directory / name
        if path.is_file():
            config = _json(path)
            break
    base_model = str(config.get("base_model", BASE_MODEL))
    revision = config.get("base_revision")
    provenance = directory / "provenance.json"
    if not revision and provenance.is_file():
        meta = _json(provenance)
        if meta.get("base_model") == base_model:
            revision = meta.get("base_model_revision")
    return base_model, (str(revision) if revision else None)


def _json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"{ROUTER_TYPE}: {path.name} unreadable: {exc}") from None
    if not isinstance(value, dict):
        raise ConfigError(f"{ROUTER_TYPE}: {path.name}: JSON object expected")
    return value


def build_strands_decider_router(
    spec: Mapping[str, Any], where: str, base_dir: Path | None = None
) -> StrandsDeciderRouter:
    """Router of a ``router: {type: strands-decider, ...}`` block (keys already checked).

    A relative ``model`` path is resolved from ``base_dir``, the configuration folder.
    """
    try:
        return StrandsDeciderRouter(
            str(spec.get("model", DEFAULT_MODEL)),
            revision=spec.get("revision"),
            sha256=spec.get("sha256"),
            base_sha256=spec.get("base_sha256"),
            device=spec.get("device", "cpu"),
            threads=spec.get("threads"),
            default_instruction=spec.get("default_instruction", DEFAULT_INSTRUCTION),
            base_dir=base_dir,
        )
    except ConfigError as exc:
        message = str(exc)
        raise ConfigError(
            message.replace(ROUTER_TYPE, where, 1) if message.startswith(ROUTER_TYPE) else message
        ) from None
