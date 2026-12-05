"""Durable writes to disk (internal helpers)."""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path
from typing import IO

__all__ = [
    "check_mode",
    "fsync_directory",
    "open_private",
    "restrict",
]

# File systems that cannot synchronize a directory: nothing to do.
_UNSUPPORTED = {errno.EINVAL, errno.ENOTSUP, errno.EBADF}


def fsync_directory(directory: str | Path) -> None:
    """Force the directory entries (creation, rename) to be written to disk.

    After ``os.replace`` or the creation of a file, ``fsync`` of the file is not enough:
    without ``fsync`` of the directory, a power cut can lose the rename or even the
    existence of the file. No effect on Windows (not supported).
    """
    if os.name == "nt":  # pragma: no cover - POSIX seulement
        return
    fd = os.open(str(directory), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    except OSError as exc:  # pragma: no cover - depends on the file system
        if exc.errno not in _UNSUPPORTED:
            raise
    finally:
        os.close(fd)


def check_mode(mode: int | None, where: str) -> int | None:
    """Validate a file mode.

    ``None`` (umask, as before 0.7.0) or permission bits within 0o777 that keep read and
    write for the owner.
    """
    if mode is None:
        return None
    if (
        isinstance(mode, bool)
        or not isinstance(mode, int)
        or mode & ~0o777
        or mode & 0o600 != 0o600
    ):
        raise ValueError(
            f"{where}: mode must be None or permission bits including 0o600, not {mode!r}"
        )
    return mode


def restrict(path: str | Path, mode: int) -> None:
    """Remove the permission bits of ``path`` beyond ``mode`` (never adds any).

    Existing files and folders are tightened this way on first use (0.7.0 migration).
    No effect outside POSIX (Windows: protect the folder with its ACLs).
    """
    if os.name != "posix":  # pragma: no cover - POSIX only
        return
    target = Path(path)
    current = stat.S_IMODE(target.stat().st_mode)
    if current & ~mode:
        target.chmod(current & mode)


def open_private(path: str | Path, mode: int, text_mode: str) -> IO[str]:
    """Open ``path`` as text (UTF-8, LF), creating it with ``mode``.

    The file is created with ``mode`` (never readable by others, even for an instant),
    and an existing file is tightened to it before being opened.
    """
    target = Path(path)
    os.close(os.open(str(target), os.O_WRONLY | os.O_CREAT, mode))
    restrict(target, mode)
    return target.open(text_mode, encoding="utf-8", newline="\n")
