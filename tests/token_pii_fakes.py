"""Fakes for the ``token-pii`` tests: no download, no onnxruntime/tokenizers/numpy/torch needed.

The fake tokenizer splits on spaces; the fake model gives each word a fixed label:
words of ``GIVEN`` → ``B-GIVEN_NAME``, of ``SURNAMES`` → ``B-SURNAME``, ``Paris`` → ``B-CITY``,
``FA-2025…`` → ``B-ACCOUNT_NUMBER``, otherwise ``O``; scores come from ``SCORES`` (default 0.99).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sys
import types
from pathlib import Path

TYPES = [
    "ACCOUNT_NUMBER",
    "AGE",
    "API_KEY",
    "BUILDING_NUMBER",
    "CITY",
    "COMPANY_NAME",
    "COUNTRY",
    "CREDIT_DEBIT_CARD",
    "CUSTOMER_ID",
    "CVV",
    "DATE",
    "DATE_OF_BIRTH",
    "DRIVERS_LICENSE",
    "EMAIL",
    "EMPLOYEE_ID",
    "FAX_NUMBER",
    "GENDER",
    "GIVEN_NAME",
    "GOVERNMENT_ID",
    "IBAN",
    "LICENSE_PLATE",
    "MAC_ADDRESS",
    "MEDICAL_RECORD_NUMBER",
    "PASSPORT",
    "PASSWORD",
    "PHONE",
    "PIN",
    "ROUTING_NUMBER",
    "SECONDARY_ADDRESS",
    "SSN",
    "STATE",
    "STREET_ADDRESS",
    "STREET_NAME",
    "SURNAME",
    "SWIFT_BIC",
    "TAX_ID",
    "TIME",
    "URL",
    "USERNAME",
    "ZIP_CODE",
]
"""The 40 types of Wismut/nym-pii-multilingual (its config.json)."""
LABELS = ["O", *(f"{bi}-{t}" for t in TYPES for bi in "BI")]
GIVEN = {"Jean", "Marie", "john", "Victor"}
SURNAMES = {"Dupont", "Hugo"}
SCORES = {"john": 0.6}
WORD = re.compile(r"\S+")


def label_of(word: str) -> int:
    if word in GIVEN:
        return LABELS.index("B-GIVEN_NAME")
    if word in SURNAMES:
        return LABELS.index("B-SURNAME")
    if word == "Paris":
        return LABELS.index("B-CITY")
    if word.startswith("FA-2025"):
        return LABELS.index("B-ACCOUNT_NUMBER")
    return 0


def logits_for(word: str) -> list[float]:
    """Logits whose softmax gives ``SCORES.get(word, 0.99)`` to the word's label."""
    p = SCORES.get(word, 0.99)
    n = len(LABELS)
    high = math.log(p * (n - 1) / (1 - p))
    return [high if i == label_of(word) else 0.0 for i in range(n)]


class Encoding:
    def __init__(self, text: str) -> None:
        words = [(m.group(), m.start(), m.end()) for m in WORD.finditer(text)]
        self.words = ["<s>", *(w for w, _, _ in words), "</s>"]
        self.offsets = [(0, 0), *((s, e) for _, s, e in words), (0, 0)]
        self.special_tokens_mask = [1, *([0] * len(words)), 1]
        self.ids = [VOCAB.setdefault(w, len(VOCAB)) for w in self.words]
        self.attention_mask = [1] * len(self.ids)


VOCAB: dict[str, int] = {}


class Tensor:
    """Like a numpy array of logits: only ``tolist()`` gives the rows."""

    def __init__(self, rows: list[list[float]]) -> None:
        self._rows = rows

    def tolist(self) -> list[list[float]]:
        return self._rows


def word_of(token_id: int) -> str:
    return next(w for w, i in VOCAB.items() if i == token_id)


def install(monkeypatch, seen: dict) -> None:
    """Fake onnxruntime, tokenizers, numpy and huggingface_hub modules."""

    class Tokenizer:
        @classmethod
        def from_file(cls, path):
            seen.setdefault("tokenizers", []).append(Path(path).name)
            return cls()

        def no_truncation(self):
            seen["no_truncation"] = True

        def no_padding(self):
            seen["no_padding"] = True

        def encode(self, text):
            seen.setdefault("encoded", []).append(text)
            return Encoding(text)

    class SessionOptions:
        intra_op_num_threads = 0

    class InferenceSession:
        def __init__(self, path, sess_options=None, providers=None):
            seen.setdefault("sessions", []).append(
                (Path(path).name, sess_options.intra_op_num_threads, providers)
            )

        def run(self, names, feeds):
            seen.setdefault("feeds", []).append(sorted(feeds))
            seen.setdefault("feed_values", []).append(dict(feeds))
            seen.setdefault("outputs", []).append(names)
            (ids,) = feeds["input_ids"]
            return [[Tensor([logits_for(word_of(i)) for i in ids])]]

    def hf_hub_download(repo_id, filename, revision=None):
        seen.setdefault("downloads", []).append((repo_id, filename, revision))
        path = seen["hub"] / filename
        if not path.is_file():
            raise FileNotFoundError(f"404: {filename} not in {repo_id}")
        return str(path)

    monkeypatch.setitem(sys.modules, "tokenizers", types.SimpleNamespace(Tokenizer=Tokenizer))
    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        types.SimpleNamespace(InferenceSession=InferenceSession, SessionOptions=SessionOptions),
    )

    # pytest.approx inspects sys.modules["numpy"]: the tests using these fakes compare rounded floats.
    def array(values, dtype=None):
        seen.setdefault("dtypes", []).append(dtype)
        return values

    monkeypatch.setitem(sys.modules, "numpy", types.SimpleNamespace(array=array, int64="int64"))
    monkeypatch.setitem(
        sys.modules, "huggingface_hub", types.SimpleNamespace(hf_hub_download=hf_hub_download)
    )


def write_model(
    directory: Path, *, model_file: str = "model.onnx", labels=LABELS, config=None
) -> dict[str, str]:
    """A fake token-classification export; returns the sha256 of its files."""
    directory.mkdir(parents=True, exist_ok=True)
    cfg = (
        config
        if config is not None
        else {
            "architectures": ["ModernBertForTokenClassification"],
            "id2label": {str(i): label for i, label in enumerate(labels)},
        }
    )
    (directory / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    (directory / "tokenizer.json").write_text("{}", encoding="utf-8")
    (directory / model_file).write_bytes(b"fake onnx " + model_file.encode())
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in directory.iterdir()
        if p.is_file()
    }
