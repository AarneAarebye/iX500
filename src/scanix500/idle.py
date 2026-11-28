"""The idle file: what an updater reads before replacing scanix500.

Every 15 s the running server (and the Mac's menu bar app) rewrites
`idle.json` with `{at, version, scanning, collecting}`. An updater installs
only while the file is fresh (under 90 s old) and says neither a scan runs nor
a button collection is open; afterwards the file naming the new version is its
health check. Queued text recognition and PDFs waiting for pickup are on disk
and survive a restart, so they don't count.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 15.0


def default_idle_path() -> Path:
    """The Mac menu bar app's idle file (the server's is `<state>/idle.json`)."""
    return Path.home() / "Library" / "Application Support" / "scanix500" / "idle.json"


def idle_record(version: str, scanning: bool, collecting: bool, now: datetime | None = None) -> dict:
    at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return {"at": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "version": version,
            "scanning": bool(scanning), "collecting": bool(collecting)}


def write_idle(path: Path, record: dict) -> None:
    """Atomically replaces `path` (readable by everyone: it holds no secret)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".idle-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(record, f)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


class IdleWriter:
    """Writes the idle file now and every `interval` seconds until stopped.
    A failing probe or write is logged and never stops the program."""

    def __init__(self, path: Path, version: str, scanning: Callable[[], bool], collecting: Callable[[], bool],
                 interval: float = INTERVAL_SECONDS):
        self._path, self._version = path, version
        self._scanning, self._collecting = scanning, collecting
        self._interval = interval
        self._stop = threading.Event()
        self._failed = False

    def write_once(self) -> None:
        try:
            write_idle(self._path, idle_record(self._version, self._scanning(), self._collecting()))
            self._failed = False
        except Exception as e:  # noqa: BLE001 - the scanner must keep working
            if not self._failed:  # one line, not one every 15 s
                logger.warning("Could not write %s: %s", self._path, e)
            self._failed = True

    def start(self) -> None:
        self.write_once()

        def loop():
            while not self._stop.wait(self._interval):
                self.write_once()
        threading.Thread(target=loop, daemon=True, name="scanix500-idle").start()

    def stop(self) -> None:
        self._stop.set()
