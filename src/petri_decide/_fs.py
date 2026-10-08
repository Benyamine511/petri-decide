"""Écritures durables sur disque (utilitaires internes)."""

from __future__ import annotations

import errno
import os
from pathlib import Path

# Systèmes de fichiers qui ne savent pas synchroniser un dossier : rien à faire.
_UNSUPPORTED = {errno.EINVAL, errno.ENOTSUP, errno.EBADF}


def fsync_directory(directory: str | Path) -> None:
    """Force l'écriture sur disque des entrées du dossier (création, renommage).

    Après ``os.replace`` ou la création d'un fichier, ``fsync`` du fichier ne suffit pas :
    sans ``fsync`` du dossier, une coupure de courant peut faire perdre le renommage ou
    l'existence même du fichier. Sans effet sous Windows (non pris en charge).
    """
    if os.name == "nt":  # pragma: no cover - POSIX seulement
        return
    fd = os.open(str(directory), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    except OSError as exc:  # pragma: no cover - dépend du système de fichiers
        if exc.errno not in _UNSUPPORTED:
            raise
    finally:
        os.close(fd)
