"""Persistence and audit hardening (0.7.0).

* audit file, its head and the checkpoint folder are private by default (POSIX: 0600
  files, 0700 folder), existing ones are tightened on first use, with an opt-out;
* one matrix of attacks on a signed audit: what is detected, and the one documented
  limit (file and head rolled back together);
* calls of a step interrupted by a crash: counted nowhere by the framework (pinned and
  documented), so the provider's own count is the reference.
"""

from __future__ import annotations

import json
import os
import secrets
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from helpers import TEMPLATE
from petri_decide import FileCheckpointStore, JsonlAuditSink, Orchestrator, verify_audit

posix = pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
COMPLEX = "Compare les offres A et B et recommande la meilleure."
KEY = secrets.token_urlsafe(32)


def ok_llm(task):  # type: ignore[no-untyped-def]
    task.charge(1)
    return "ok"


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def runs(path: Path, count: int = 3, **options: object) -> list[str]:
    with JsonlAuditSink(path, **options) as sink:  # type: ignore[arg-type]
        orch = Orchestrator(TEMPLATE, executors={"llm": ok_llm}, audit=sink, audit_key=KEY)
        for i in range(1, count + 1):
            orch.run(COMPLEX, run_id=f"r{i}")
    return path.read_text(encoding="utf-8").splitlines()


# --- permissions ----------------------------------------------------------------------


@posix
def test_new_audit_file_and_head_are_private(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    runs(path, count=1)
    assert mode(path) == 0o600
    assert mode(tmp_path / "audit.jsonl.head") == 0o600


@posix
def test_existing_audit_file_is_tightened_and_opt_out_keeps_it(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    path.touch(mode=0o644)
    path.chmod(0o644)
    runs(path, count=1)
    assert mode(path) == 0o600
    other = tmp_path / "shared.jsonl"
    other.touch()
    other.chmod(0o640)
    runs(other, count=1, mode=None)
    assert mode(other) == 0o640


@posix
def test_custom_audit_mode(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    runs(path, count=1, mode=0o640)
    assert mode(path) == 0o640


def test_invalid_audit_mode_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="mode"):
        JsonlAuditSink(tmp_path / "a.jsonl", mode=0o1777)


@posix
def test_checkpoint_folder_and_files_are_private(tmp_path: Path) -> None:
    folder = tmp_path / "checkpoints"
    store = FileCheckpointStore(folder)
    orch = Orchestrator(TEMPLATE, executors={"llm": ok_llm}, checkpoints=store)
    orch.run(COMPLEX, run_id="r1")
    assert mode(folder) == 0o700
    files = [p for p in folder.iterdir() if p.is_file()]
    assert files and all(mode(p) == 0o600 for p in files), {p.name: oct(mode(p)) for p in files}


@posix
def test_existing_checkpoint_folder_is_tightened_unless_shared(tmp_path: Path) -> None:
    folder = tmp_path / "checkpoints"
    folder.mkdir(mode=0o755)
    folder.chmod(0o755)
    FileCheckpointStore(folder)
    assert mode(folder) == 0o700
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o750)
    FileCheckpointStore(shared, private=False)
    assert mode(shared) == 0o750


# --- attacks on a signed audit --------------------------------------------------------


def _drop_run(lines: list[str], run_id: str) -> list[str]:
    return [line for line in lines if json.loads(line)["run_id"] != run_id]


def _modify(lines: list[str]) -> list[str]:
    lines = list(lines)
    event = json.loads(lines[2])
    event["transition"] = "deploy"
    lines[2] = json.dumps(event, ensure_ascii=False, sort_keys=True)
    return lines


ATTACKS = {
    "modification": _modify,
    "deletion of a middle event": lambda lines: lines[:2] + lines[3:],
    "deletion of a middle run": lambda lines: _drop_run(lines, "r2"),
    "truncation of the last run": lambda lines: _drop_run(lines, "r3"),
    "truncation inside a run": lambda lines: lines[:-1],
}


@pytest.mark.parametrize("attack", sorted(ATTACKS))
def test_attack_on_a_signed_audit_is_detected(tmp_path: Path, attack: str) -> None:
    path = tmp_path / "audit.jsonl"
    lines = runs(path)
    assert verify_audit(path, key=KEY).ok
    path.write_text("\n".join(ATTACKS[attack](lines)) + "\n", encoding="utf-8")
    assert not verify_audit(path, key=KEY).ok


def test_rollback_of_the_file_alone_is_detected_by_its_head(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    before = runs(path, count=2)
    saved = list(before)
    runs(path, count=3)  # same file: more runs, head advanced
    path.write_text("\n".join(saved) + "\n", encoding="utf-8")
    assert not verify_audit(path, key=KEY).ok


def test_rollback_of_file_and_head_together_is_the_documented_limit(tmp_path: Path) -> None:
    path, head = tmp_path / "audit.jsonl", tmp_path / "audit.jsonl.head"
    runs(path, count=1)
    old_file, old_head = path.read_bytes(), head.read_bytes()
    runs(path, count=2)
    exported = json.loads(head.read_text(encoding="utf-8"))  # copy kept on write-once storage
    path.write_bytes(old_file)
    head.write_bytes(old_head)
    local = verify_audit(path, key=KEY)
    assert local.ok  # not detectable from the file and its head alone
    assert any("write-once" in warning for warning in local.warnings)
    assert not verify_audit(path, key=KEY, head=exported).ok  # the exported head catches it


def test_wrong_key_and_no_key_never_pass_a_signed_audit(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    runs(path, count=1)
    assert not verify_audit(path, key=secrets.token_urlsafe(32)).ok
    unkeyed = verify_audit(path, key=None, key_env=None)
    assert not unkeyed.ok or unkeyed.warnings


# --- calls interrupted by a crash ----------------------------------------------------

CHILD = textwrap.dedent(
    """
    import os, sys
    from pathlib import Path
    from petri_decide import FileCheckpointStore, JsonlAuditSink, Orchestrator

    template, folder, ledger = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])

    def crashing_llm(task):
        task.charge(1)
        with ledger.open("a") as out:  # the provider's own count of real calls
            out.write("call\\n")
        os._exit(3)  # the process dies inside the step, after the call

    orch = Orchestrator(
        template,
        executors={"llm": crashing_llm},
        checkpoints=FileCheckpointStore(folder / "checkpoints"),
        audit=JsonlAuditSink(folder / "audit.jsonl"),
    )
    orch.run("Compare les offres A et B et recommande la meilleure.", run_id="crash")
    """
)


def test_calls_of_a_step_interrupted_by_a_crash_are_not_counted(tmp_path: Path) -> None:
    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    ledger = tmp_path / "ledger.txt"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    child = subprocess.run(
        [sys.executable, str(script), str(TEMPLATE), str(tmp_path), str(ledger)],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert child.returncode == 3, child.stderr

    def counted_llm(task):  # type: ignore[no-untyped-def]
        task.charge(1)
        with ledger.open("a") as out:
            out.write("call\n")
        return "ok"

    orch = Orchestrator(
        TEMPLATE,
        executors={"llm": counted_llm},
        checkpoints=FileCheckpointStore(tmp_path / "checkpoints"),
        audit=JsonlAuditSink(tmp_path / "audit.jsonl"),
    )
    result = orch.resume("crash")
    orch.close()
    real_calls = ledger.read_text(encoding="utf-8").count("call")
    assert real_calls == 2  # one lost in the crash, one on the replayed step
    assert result.calls == 1  # the framework counts the calls of completed steps only
    events = [
        json.loads(line)
        for line in (tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    started = [e for e in events if e["kind"] == "execution_started"]
    fired = [e for e in events if e["kind"] == "fired" and e.get("calls")]
    # The audit shows the interrupted execution: started twice, completed once.
    assert [e["transition"] for e in started].count("run_llm") == 2
    assert [(e["transition"], e["calls"]) for e in fired] == [("run_llm", 1)]
