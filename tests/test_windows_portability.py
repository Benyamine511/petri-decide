"""Phase 4 (E): Windows portability, tested by simulation on Linux/macOS.

Fixed before 0.4:
* ``ConformalCalibration.save/load`` and ``load_labeled`` used the default encoding
  (cp1252 on Windows): accents silently corrupted;
* ``release`` deleted the ``.lock`` while still open (refused by Windows: ``.lock`` files
  left at each run); the ``msvcrt`` lock was on byte 0, making the holder unreadable for
  the other processes;
* ``os.replace`` fails on Windows if the target is open elsewhere: no retry;
* the CLI crashed (``UnicodeEncodeError``) on ``✓``/``→`` with an output redirected in
  cp1252;
* line endings: JSONL/JSON written with ``\\r\\n`` on Windows;
* ``CON``, ``NUL``... accepted as ``run_id`` (impossible files on Windows).

Not run here: a real Windows (see the CI, windows-latest matrix).
"""

from __future__ import annotations

import errno
import io
import os
import subprocess
import sys
import textwrap
import types
from pathlib import Path

import pytest

from helpers import ROOT, TEMPLATE
from petri_decide import CheckpointError, FileCheckpointStore, RunLockedError
from petri_decide.cli import _safe_console, main
from petri_decide.persistence import store as store_module


class FakeMsvcrt(types.ModuleType):
    """Simulated ``msvcrt.locking``: exclusive byte lock, released on close."""

    LK_UNLCK, LK_LOCK, LK_NBLCK = 0, 1, 2

    def __init__(self) -> None:
        super().__init__("msvcrt")
        self.locks: dict[tuple[int, int, int], int] = {}
        self.offsets: list[int] = []

    def locking(self, fd: int, mode: int, nbytes: int) -> None:
        st = os.fstat(fd)
        offset = os.lseek(fd, 0, os.SEEK_CUR)
        self.offsets.append(offset)
        key = (st.st_dev, st.st_ino, offset)
        holder = self.locks.get(key)
        if holder is not None and holder != fd and self._alive(holder, key):
            raise PermissionError(errno.EACCES, "Permission denied")  # like Windows
        self.locks[key] = fd

    @staticmethod
    def _alive(fd: int, key: tuple[int, int, int]) -> bool:
        try:
            st = os.fstat(fd)
        except OSError:
            return False  # closed: Windows releases the lock
        return (st.st_dev, st.st_ino) == key[:2]


@pytest.fixture
def windows(monkeypatch):
    """Simulates Windows for the checkpoint storage (flag + msvcrt + unlink)."""
    fake = FakeMsvcrt()
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    monkeypatch.setattr(store_module, "_WINDOWS", True)
    open_files: list[io.IOBase] = []
    real_open, real_unlink = Path.open, Path.unlink

    def tracking_open(self, *args, **kwargs):
        stream = real_open(self, *args, **kwargs)
        open_files.append(stream)
        return stream

    def windows_unlink(self, missing_ok=False):
        # Windows refuses to delete a file that is still open (without FILE_SHARE_DELETE).
        for stream in open_files:
            if not stream.closed and Path(stream.name) == self:
                raise PermissionError(errno.EACCES, f"file open: {self}")
        return real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "open", tracking_open)
    monkeypatch.setattr(Path, "unlink", windows_unlink)
    return fake


def test_claim_release_removes_the_lock_file_on_windows(tmp_path, windows):
    store = FileCheckpointStore(tmp_path)
    store.claim("r1")
    assert (tmp_path / "r1.lock").exists()
    assert windows.offsets == [store_module._LOCK_OFFSET]  # far from the readable content
    store.release("r1")
    assert not (tmp_path / "r1.lock").exists()  # before: left behind (deleted while still open)
    store.claim("r1")  # can be reserved again
    store.release("r1")


def test_conflict_names_the_holder_on_windows(tmp_path, windows):
    first, second = FileCheckpointStore(tmp_path), FileCheckpointStore(tmp_path)
    first.claim("r1")
    with pytest.raises(RunLockedError, match=f"process {os.getpid()}"):
        second.claim("r1")
    first.release("r1")
    second.claim("r1")
    second.release("r1")


def test_lock_of_a_dead_process_is_released_on_windows(tmp_path, windows):
    crashed = FileCheckpointStore(tmp_path)
    crashed.claim("r1")
    crashed._held.pop("r1").close()  # the system closes the file of a dead process
    assert (tmp_path / "r1.lock").exists()
    other = FileCheckpointStore(tmp_path)
    other.claim("r1")
    other.release("r1")
    assert not (tmp_path / "r1.lock").exists()


def test_purge_leaves_no_lock_files_on_windows(tmp_path, windows):
    store = FileCheckpointStore(tmp_path)
    for run_id in ("a", "b"):
        store.save(run_id, {"finished": True})
    assert store.purge(0) == ["a", "b"]
    assert sorted(p.name for p in tmp_path.iterdir()) == []


def test_replace_is_retried_on_windows_only(tmp_path, monkeypatch):
    calls = []
    real_replace = os.replace

    def flaky(src, dst):
        calls.append(dst)
        if len(calls) < 3:
            raise PermissionError(errno.EACCES, "ouvert par un autre processus")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    monkeypatch.setattr(store_module.time, "sleep", lambda s: None)
    monkeypatch.setattr(store_module, "_WINDOWS", True)
    store = FileCheckpointStore(tmp_path)
    store.save("r1", {"a": 1})
    assert len(calls) == 3 and store.load("r1") == {"a": 1}

    calls.clear()
    monkeypatch.setattr(store_module, "_WINDOWS", False)  # POSIX: real error, no retry
    with pytest.raises(PermissionError, match="ouvert par un autre processus"):
        store.save("r2", {"a": 1})
    assert len(calls) == 1
    assert not list(tmp_path.glob(".tmp-*"))  # temporary file cleaned up


@pytest.mark.parametrize("run_id", ["CON", "nul", "Com1", "lpt9.old", "AUX"])
def test_windows_reserved_names_are_rejected_everywhere(run_id):
    with pytest.raises(CheckpointError, match="name reserved by Windows"):
        store_module.check_run_id(run_id)


@pytest.mark.parametrize("run_id", ["console", "null", "com10", "a.con"])
def test_similar_names_are_fine(run_id):
    assert store_module.check_run_id(run_id) == run_id


def test_console_never_crashes_on_cp1252():
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252", newline="\n")  # no \r on Windows
    assert _safe_console(stream) is stream
    stream.write("✓ prêt → ok\n")
    stream.flush()
    assert raw.getvalue() == b"\\u2713 pr\xeat \\u2192 ok\n"
    utf8 = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
    _safe_console(utf8)
    assert utf8.errors == "strict"  # UTF-8 console unchanged


def test_cli_doctor_with_a_cp1252_stdout(monkeypatch):
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    assert main(["doctor", str(TEMPLATE)]) == 0
    sys.stdout.flush()
    assert b"\\u2713 workflow" in raw.getvalue()


def test_text_files_are_written_with_lf_and_utf8(tmp_path, monkeypatch):
    seen = []
    real_write_text, real_open = Path.write_text, Path.open

    def write_text(self, data, encoding=None, errors=None, newline=None):
        seen.append((self.name, encoding, newline))
        return real_write_text(self, data, encoding=encoding, errors=errors, newline=newline)

    def open_(self, mode="r", *args, **kwargs):
        if "a" in mode and self.suffix == ".jsonl":
            seen.append((self.name, kwargs.get("encoding"), kwargs.get("newline")))
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", write_text)
    monkeypatch.setattr(Path, "open", open_)
    labeled = ROOT / "examples" / "labeled.jsonl"
    out = tmp_path / "res.jsonl"
    assert (
        main(
            [
                "run",
                str(TEMPLATE),
                "Résume ce texte.",
                "--out",
                str(out),
                "--audit",
                str(tmp_path / "audit.jsonl"),
                "--allow-approve-all",
            ]
        )
        == 0
    )
    assert (
        main(
            [
                "calibrate",
                str(TEMPLATE),
                str(labeled),
                "--conformal",
                "--alpha",
                "0.2",
                "--out",
                str(tmp_path / "cal.json"),
            ]
        )
        == 0
    )
    assert main(["init", str(tmp_path / "projet")]) == 0
    names = {name: (enc, nl) for name, enc, nl in seen}
    for name in ("res.jsonl", "audit.jsonl", "cal.json", "workflow.yaml", ".env.example"):
        assert names[name] == ("utf-8", "\n"), name


def test_no_default_encoding_anywhere(tmp_path):
    """Under ``-X warn_default_encoding``, any open without an encoding becomes an error."""
    script = textwrap.dedent(
        f"""
        import sys
        from petri_decide.cli import main
        from petri_decide.routing.calibration import load_labeled
        from petri_decide import ConformalCalibration
        d = {str(tmp_path)!r}
        tpl = {str(TEMPLATE)!r}
        lab = {str(ROOT / "examples" / "labeled.jsonl")!r}
        assert main(["init", d + "/p", "--template", "openai"]) == 0
        assert main(["run", tpl, "Résume ce texte.", "--out", d + "/r.jsonl",
                     "--audit", d + "/a.jsonl", "--checkpoints", d + "/ck",
                     "--retention", "0", "--allow-approve-all"]) == 0
        assert main(["calibrate", tpl, lab, "--conformal", "--alpha", "0.2",
                     "--out", d + "/c.json"]) == 0
        ConformalCalibration.load(d + "/c.json")
        assert load_labeled(lab)
        assert main(["audit-verify", d + "/a.jsonl"]) == 0
        main(["doctor", d + "/p/workflow.yaml", "--json"])
        """
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-X",
            "warn_default_encoding",
            "-W",
            "error::EncodingWarning",
            "-c",
            script,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    assert proc.returncode == 0, proc.stderr[-2000:]


def test_labeled_file_is_read_as_utf8_whatever_the_locale(tmp_path, monkeypatch):
    """Before: ``read_text()`` without encoding (cp1252 on Windows: "RÃ©sume")."""
    from petri_decide.routing.calibration import load_labeled

    path = tmp_path / "l.jsonl"
    path.write_text('{"text": "Résume ça → vite", "label": "simple"}\n', encoding="utf-8")
    real = Path.read_text
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda self, encoding=None, errors=None: real(
            self, encoding=encoding or "cp1252", errors=errors
        ),
    )  # simulates Windows' default encoding
    assert load_labeled(path)[0].text == "Résume ça → vite"


@pytest.mark.skipif(sys.platform == "win32", reason="droits POSIX")
def test_checkpoints_are_private_on_posix(tmp_path):
    store = FileCheckpointStore(tmp_path)
    store.save("r1", {"text": "données brutes"})
    assert (tmp_path / "r1.json").stat().st_mode & 0o777 == 0o600
