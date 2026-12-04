"""Tests review 0.5.0 (T-RAISES, T-RW, T-HOOKS, T-NOISE, T-DUP): hygiene of the suite.

These tests check the test suite itself: precise ``pytest.raises``, no leaked resource,
re-runnable tests, quiet fake servers and no duplicated test.
"""

from __future__ import annotations

import ast
import io
import subprocess
import sys
import tomllib
from contextlib import redirect_stderr
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent

# Exceptions raised by the test itself (sentinels) or exit codes checked separately:
# their type already identifies the expected path, no message to match.
_SENTINELS = {"Crash", "KeyboardInterrupt", "SystemExit"}


def _test_files():
    return sorted(TESTS.rglob("test_*.py"))


def _unmatched_raises(path: Path) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "raises"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "pytest"
        ):
            continue
        if any(k.arg == "match" for k in node.keywords) or len(node.args) > 1:
            continue
        expected = ast.unparse(node.args[0]) if node.args else ""
        if expected in _SENTINELS:
            continue
        found.append(f"{path.name}:{node.lineno}: pytest.raises({expected})")
    return found


def test_every_raises_checks_its_message():
    """T-RAISES: an exception of the library is checked by its message too."""
    missing = [site for path in _test_files() for site in _unmatched_raises(path)]
    assert missing == []


def test_no_overly_broad_raises():
    broad = [
        f"{path.name}:{node.lineno}"
        for path in _test_files()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "raises"
        and node.args
        and ast.unparse(node.args[0]) in ("Exception", "BaseException")
    ]
    assert broad == []


def test_resource_warnings_fail_the_suite():
    """T-RW: an unclosed file, socket or sqlite connection makes the suite fail."""
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    filters = config["tool"]["pytest"]["ini_options"]["filterwarnings"]
    assert "error::ResourceWarning" in filters


def test_hook_test_can_run_twice_in_one_process(tmp_path):
    """T-HOOKS: test_hooks imports a module from tmp_path; a second run must not conflict."""
    script = (
        "import sys, pytest\n"
        "args = ['-q', '-p', 'no:cacheprovider', '-p', 'no:randomly', '-o', 'addopts=',\n"
        "        '-p', 'no:xdist', sys.argv[1]]\n"
        "first = pytest.main(args)\n"
        "second = pytest.main(args)\n"
        "sys.exit(int(first) or int(second))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script, f"{TESTS / 'test_orchestrator.py'}::test_hooks"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout[-2000:]


def test_fake_servers_ignore_client_disconnects():
    """T-NOISE: a client that hangs up (deadline tests) prints no BrokenPipeError."""
    sys.path.insert(0, str(TESTS))
    try:
        from quiet_server import QuietHTTPServer
    finally:
        sys.path.remove(str(TESTS))
    server = QuietHTTPServer.__new__(QuietHTTPServer)
    stderr = io.StringIO()
    for error in (BrokenPipeError(32, "Broken pipe"), ConnectionResetError(104, "reset")):
        with redirect_stderr(stderr):
            try:
                raise error
            except OSError:
                server.handle_error(None, ("127.0.0.1", 0))
    assert stderr.getvalue() == ""
    constructed = [
        f"{path.name}:{node.lineno}"
        for path in [*_test_files(), TESTS / "fake_openai.py"]
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in ("HTTPServer", "ThreadingHTTPServer")
    ]
    assert constructed == []


def test_pii_cases_are_not_duplicated_in_test_gate():
    """T-DUP: the PII detector is tested in test_pii_detector.py only."""
    tree = ast.parse((TESTS / "test_gate.py").read_text(encoding="utf-8"))
    uses = sorted(
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and node.id == "detect_pii"
    )
    assert uses == []
    sys.path.insert(0, str(TESTS))
    try:
        import test_pii_detector as pii
    finally:
        sys.path.remove(str(TESTS))
    for text in ("+33 6 12 34 56 78", "FR76 3000 6000 0112 3456 7890 189"):
        assert text in pii.POSITIVES
    for text in ("Commande 12345", "Le 12/03/2024", "Bonjour"):
        assert text in pii.NEGATIVES


@pytest.mark.parametrize("name", ["test_pii_detector_positives", "test_pii_detector_negatives"])
def test_former_duplicates_are_gone(name):
    assert name not in (TESTS / "test_gate.py").read_text(encoding="utf-8")


# -- T3-3 (third round of 0.6.0): skips counted the same way everywhere ----------------


# Modules of extras outside ``[dev]`` (``[onnx]``, ``[gliner]``): absent from the CI job
# without onnx. A module-level ``importorskip`` of a ``[dev]`` dependency (pydantic-ai)
# never skips in the suite and guards the imports that follow it, so it stays.
_OUTSIDE_DEV = {"onnxruntime", "tokenizers", "numpy", "gliner2", "huggingface_hub", "torch"}


def _module_level_importorskip(path: Path) -> list[int]:
    lines = []
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        value = node.value if isinstance(node, (ast.Expr, ast.Assign)) else None
        if (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Attribute)
            and value.func.attr == "importorskip"
            and value.args
            and isinstance(value.args[0], ast.Constant)
            and value.args[0].value in _OUTSIDE_DEV
        ):
            lines.append(node.lineno)
    return lines


def test_no_module_level_importorskip_of_an_extra_outside_dev():
    """A module-level ``importorskip`` skips the whole file at collection time.

    pytest then counts it once in the summary ("10 skipped") but prints no ``s`` in the
    progress line (9 ``s``), in series and under xdist alike: the 9-versus-10 gap the
    test review saw without onnx. A ``skipif`` mark skips each test, so both counts agree.
    """
    found = {
        str(path.relative_to(ROOT)): lines
        for path in _test_files()
        if (lines := _module_level_importorskip(path))
    }
    assert not found


def test_subprocess_tests_run_the_installed_package_not_src():
    """Round 3b (Tests R3-4): a test that starts Python must not put ``src`` first.

    ``PYTHONPATH=src`` or ``sys.path.insert(0, ".../src")`` in a child process hid that the
    third-round strict mode only worked from the source tree. The suite is run on the
    installed wheel: child processes must import the same installed package.
    """
    offenders = []
    for path in _test_files():
        if path.name == "test_suite_hygiene.py":
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if ("PYTHONPATH" in line and "SRC" in line) or (
                "sys.path.insert" in line and ("src" in line or "{src" in line)
            ):
                offenders.append(f"{path.name}:{number}")
    assert offenders == []
