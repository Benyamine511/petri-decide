"""Durable writes to disk (internal helpers)."""

from __future__ import annotations

import errno
import os
from pathlib import Path

__all__ = [
    "fsync_directory",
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
