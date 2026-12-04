"""Third round of 0.5.1 (RevueCode RC2-3): pinning ``sha256:`` keeps the routing context.

The context already covers the content of the export (model, runtime and tokenizer
fingerprints). Adding pins after a calibration, or writing them in another case, must not
invalidate it: otherwise following the E3 advice (pin) forces a recalibration.
"""

import pytest

from helpers import EXAMPLES
from petri_decide import Orchestrator
from petri_decide.routing import calibrate_conformal, gliner, load_labeled
from test_revuecode_second_round import _export, _onnx_config, _quiet_and_fresh  # noqa: F401


def _context(export, sha256=None):
    raw = _onnx_config(str(export))
    if sha256 is not None:
        raw["routing"]["router"]["sha256"] = sha256
    return Orchestrator(raw, audit_key_env=None).gates["tri"].routing_context


def _digests(export):
    return {
        name: gliner.file_sha256(export / name)
        for name in ("gliner_onnx.py", "model.onnx", "tokenizer.json")
    }


@pytest.mark.parametrize(
    "files", [("model.onnx",), ("gliner_onnx.py",), ("gliner_onnx.py", "model.onnx")]
)
def test_pinning_after_calibration_keeps_the_context(tmp_path, files):
    export = _export(tmp_path / "export")
    digests = _digests(export)
    assert _context(export) == _context(export, {f: digests[f] for f in files})


def test_the_case_of_the_pins_does_not_change_the_context(tmp_path):
    export = _export(tmp_path / "export")
    lower = {f: d.lower() for f, d in _digests(export).items()}
    upper = {f: d.upper() for f, d in lower.items()}
    assert _context(export, lower) == _context(export, upper)


def test_a_calibration_without_pins_loads_with_pins(tmp_path):
    export = _export(tmp_path / "export")
    gate = Orchestrator(_onnx_config(str(export)), audit_key_env=None).gates["tri"]
    calibration = calibrate_conformal(gate, load_labeled(EXAMPLES / "labeled.jsonl"), alpha=0.2)
    path = tmp_path / "tri.conformal.json"
    calibration.save(path)
    raw = _onnx_config(str(export))
    raw["routing"]["router"]["sha256"] = {"gliner_onnx.py": _digests(export)["gliner_onnx.py"]}
    raw["routing"]["conformal"] = str(path)
    Orchestrator(raw, audit_key_env=None)  # no ConfigError (stale context)


def test_a_modified_model_still_changes_the_context(tmp_path):
    one = _export(tmp_path / "one")
    two = _export(tmp_path / "two", model=b"other-bytes")
    assert _context(one, _digests(one)) != _context(two, _digests(two))
