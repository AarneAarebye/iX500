"""Keeps the ScanSnap drivers loaded for the life of the server.

The server shuts SANE down after every look at a scanner (a SANE kept open reads a stale USB handle after the scanner was
switched off and on). Shutting down also unloads the driver, and the fujitsu and epjitsu drivers don't release libusb
first, so every button check left two files open. After about twenty minutes with the iX500 on, the server reached its
limit of 1024 open files and spun on one core (0.14.0, found 2026-12-30). A driver that stays loaded is initialised again
with the libusb it already has, and nothing piles up."""

from __future__ import annotations

import ctypes
import logging
import os
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger(__name__)

LEAKING_BACKENDS = ("fujitsu", "epjitsu")


def keep_backends_loaded(load: Callable[..., object] = ctypes.CDLL, *, lib_root: Path = Path("/usr/lib")) -> None:
    """Loads each driver with RTLD_NODELETE. Never raises: without it the server still scans."""
    found = 0
    for name in LEAKING_BACKENDS:
        library = f"libsane-{name}.so.1"
        for path in [*lib_root.glob(f"sane/{library}"), *lib_root.glob(f"*/sane/{library}")]:
            try:
                load(str(path), mode=os.RTLD_NOW | os.RTLD_NODELETE)
                found += 1
            except OSError as e:
                logger.warning("Could not keep %s loaded: %s", library, e)
    if not found:
        logger.warning("No SANE driver was kept loaded: with a ScanSnap switched on, open files may pile up")
