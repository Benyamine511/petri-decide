"""Tests T2-3: the suite can run twice in the same process (IDE runners, ``pytest-repeat``).

A module written into ``tmp_path`` and imported by a test stayed in ``sys.modules``; the
second run then imported a file of the same name from another directory and failed
("name conflict: module ... is already loaded").
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

AFFECTED = [
    "tests/test_auto_models.py::test_python_executor_from_yaml_resumes_in_a_new_orchestrator",
    "tests/test_cli.py::test_run_jsonl_to_jsonl_and_errors",
    "tests/test_executor_options.py::test_yaml_accepts_the_same_names_for_both_executors",
    "tests/test_executors.py::test_python_executor",
    "tests/test_executors.py::test_build_executor",
]

SCRIPT = """
import sys, pytest
args = ["-q", "-p", "no:cacheprovider", "-p", "no:xdist", "-p", "no:randomly", "-o", "addopts="]
codes = [int(pytest.main(args + sys.argv[1:])) for _ in range(2)]
print("CODES", codes)
sys.exit(max(codes))
"""


def test_tests_writing_modules_in_tmp_path_can_rerun_in_the_same_process():
    done = subprocess.run(
        [sys.executable, "-c", SCRIPT, *AFFECTED],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert "CODES [0, 0]" in done.stdout, done.stdout[-3000:]
