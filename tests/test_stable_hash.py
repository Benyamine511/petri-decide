"""Phase 3, item 10: deterministic fingerprints (``stable_hash``, ``output_hash``).

In 0.3.0, any non-JSON value was hashed through ``repr``: the order of a ``set`` of texts
changes from one process to another (``PYTHONHASHSEED``), an arbitrary object has a
memory address in its ``repr``, and a ``repr=False`` dataclass field was ignored.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pydantic import BaseModel

from helpers import TEMPLATE
from petri_decide import MemoryAuditSink, Orchestrator, load_config
from petri_decide.audit import stable_hash


def _old_formula(value):
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


@pytest.mark.parametrize(
    "value", [{"b": [1, 2.5, None, True], "a": {"é": "x"}}, [], "texte", 3, None]
)
def test_json_values_keep_their_0_3_0_hash(value):
    assert stable_hash(value) == _old_formula(value)


def test_config_fingerprint_is_unchanged():
    config = load_config(TEMPLATE)
    assert config.fingerprint == _old_formula({"config": dict(config.raw), "conformal": {}})


def _hash_in_subprocess(seed: str) -> str:
    code = (
        "from petri_decide.audit import stable_hash\n"
        "print(stable_hash({'s': {'alpha', 'beta', 'gamma', 'delta', 'epsilon'},"
        " 'f': frozenset({'x', 'y', 'z', 'w'})}))\n"
    )
    env = {**os.environ, "PYTHONHASHSEED": seed}  # the installed package (round 3b)
    out = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=False
    )
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def test_sets_hash_the_same_in_every_process():
    assert len({_hash_in_subprocess(seed) for seed in ("1", "2", "3", "4", "5")}) == 1


def test_set_hash_does_not_depend_on_insertion_order():
    assert (
        stable_hash({"a", "b", "c"}) == stable_hash({"c", "b", "a"}) == stable_hash(["a", "b", "c"])
    )


@dataclass
class Secretive:
    visible: int
    hidden: str = field(default="", repr=False)


class Model(BaseModel):
    x: int
    tags: list[str]


def test_dataclasses_and_models_are_hashed_by_content():
    assert stable_hash(Secretive(1, "a")) != stable_hash(Secretive(1, "b"))
    assert stable_hash(Secretive(1, "a")) == stable_hash({"visible": 1, "hidden": "a"})
    assert stable_hash(Model(x=1, tags=["t"])) == stable_hash({"x": 1, "tags": ["t"]})


def test_non_text_keys_like_json():
    assert stable_hash({1: "a", "b": 2}) == stable_hash({"1": "a", "b": 2})
    with pytest.raises(TypeError, match="colliding"):
        stable_hash({1: "a", "1": "b"})


def test_values_without_canonical_form_are_refused():
    with pytest.raises(TypeError, match="cannot be canonicalized"):
        stable_hash(object())
    with pytest.raises(TypeError, match="cannot be canonicalized"):
        stable_hash({"f": lambda: None})


def test_unhashable_output_is_flagged_in_the_audit():
    class Opaque:
        pass

    from helpers import load_yaml

    config = load_yaml(TEMPLATE)
    del config["output_guard"]  # 0.7.0: an opaque output would be blocked before the audit
    sink = MemoryAuditSink()
    result = Orchestrator(config, executors={"agent": lambda t: Opaque()}, audit=sink).run(
        "Résume ce paragraphe."
    )
    assert result.ok
    fired = next(e for e in sink.events if e.kind == "fired" and e.transition == "run_simple")
    assert fired.output_hash is None
    assert fired.extra["output_unhashable"] == "Opaque"


def test_config_with_a_non_json_value_is_a_clear_error():
    from helpers import load_yaml
    from petri_decide import ConfigError

    config = load_yaml(TEMPLATE)
    config["description"] = object()
    with pytest.raises(ConfigError, match="cannot be canonicalized"):
        load_config(config)
    config["description"] = Path("chemin")  # a path is still accepted
    assert load_config(config).fingerprint
