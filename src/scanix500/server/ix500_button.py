"""The iX500's Scan button on a hub: one press scans everything in the feeder into Dossiary's tray of new scans.

The iX500 is switched off most of the time, so only the list of USB devices is looked at until it appears there; then
the button is read every 1.5 s until it is gone again. Tried on the real scanner on 2026-12-29: ten of ten presses
seen, and the reading didn't stop the iX500 from switching itself off."""

from __future__ import annotations

import logging
import secrets
import shutil
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from scanix500.menubar.bridge import ScanBusyError
from scanix500.menubar.button_watcher import button_pressed, resolve_device_name, sane_exit
from scanix500.menubar.profiles import Profile
from scanix500.scanners import IX500_ID, get_scanner, usb_ids
from scanix500.server.button_events import ButtonEvents
from scanix500.server.button_pairing import ButtonPairing
from scanix500.server.button_scans import ButtonScanStore
from scanix500.server.buttons import (DEFAULT_LANGUAGES, JOIN_SECONDS, MIN_FREE_BYTES, RESOLVE_FAIL_LOG_EVERY,
                                      RESOLVE_RETRY_TICKS, SETTLE_TICKS, TRAY_MIN_FREE_BYTES, free_bytes, page_count)
from scanix500.server.config import ServerConfig
from scanix500.server.runtime import READ_WAIT_SECONDS, ServerScanTrigger

logger = logging.getLogger(__name__)


class IX500Button:
    """Takes ButtonWatcher's place while the tray is on: a press pairs a waiting computer, otherwise it scans."""

    def __init__(self, pairing: ButtonPairing, trigger: ServerScanTrigger, store: ButtonScanStore, cfg: ServerConfig, *,
                 usb: Callable[[], set] = usb_ids, resolve: Callable[[], str | None] = resolve_device_name,
                 pressed: Callable[[str], bool] = button_pressed, reset: Callable[[], None] = sane_exit,
                 events: ButtonEvents | None = None, free: Callable[[Path], int] = free_bytes,
                 clock: Callable[[], float] = time.time, interval: float = 1.5):
        self._pairing, self._trigger, self._store, self._cfg = pairing, trigger, store, cfg
        self._usb, self._resolve, self._pressed, self._reset = usb, resolve, pressed, reset
        self._events, self._free, self._clock, self._interval = events, free, clock, interval
        self._usb_id = get_scanner(IX500_ID).usb_id
        self._tmp = cfg.state_dir / "ix500-tmp"
        self._kept = self._tmp / "kept"
        self._present = False
        self._ready = False  # announced once for each switch-on
        self._held = False  # a press counts once, however long the button is down
        self._device: str | None = None
        self._settle_left = 0
        self._resolve_wait = 0
        self._resolve_failures = 0
        self._stop = threading.Event()
        self._poller_done = threading.Event()
        self._thread: threading.Thread | None = None

    # -- one tick ---------------------------------------------------------
    def poll_once(self) -> None:
        down = self._read()
        if down is None:
            return
        if not self._ready:
            self._ready = True
            self._announce("ready")
        new_press = down and not self._held
        self._held = down
        if not new_press:
            return
        if self._pairing.has_pending():
            self._pairing.press()
        else:
            self.scan()

    def _read(self) -> bool | None:
        """Is the button down? None when that can't be told in this tick."""
        if self._usb_id not in self._usb():
            if self._present:
                logger.info("iX500 disappeared from USB")
            self._present = self._held = self._ready = False
            self._device = None
            self._resolve_wait = self._resolve_failures = 0
            self._settle_left = SETTLE_TICKS
            return None
        if not self._present:
            self._present = True
            logger.info("iX500 appeared on USB")
        if self._settle_left > 0:
            self._settle_left -= 1
            return None
        if self._device is None and self._resolve_wait > 0:
            self._resolve_wait -= 1
            return None
        if self._trigger.scanning:
            return None
        try:
            with self._trigger.exclusive(wait=READ_WAIT_SECONDS):
                try:
                    if self._device is None:
                        self._device = self._resolve()
                        if self._device is None:
                            self._note_missing()
                            return None
                        self._resolve_failures = 0
                        logger.info("iX500 resolved: %s", self._device)
                    return bool(self._pressed(self._device))
                except Exception:
                    self._device = None
                    raise
                finally:
                    self._reset()  # a SANE kept open reads a stale handle after the next switch-on
        except ScanBusyError:
            return None

    def _note_missing(self) -> None:
        self._resolve_wait = RESOLVE_RETRY_TICKS
        if self._resolve_failures % RESOLVE_FAIL_LOG_EVERY == 0:
            logger.warning("iX500 is on USB but SANE does not list it yet (failed lookups: %d); trying again in a few "
                           "seconds", self._resolve_failures + 1)
        self._resolve_failures += 1

    # -- scanning ---------------------------------------------------------
    def _announce(self, name: str) -> None:
        if self._events is not None:
            self._events.record(name)

    def scan(self) -> None:
        if (self._free(self._cfg.tray_path) < TRAY_MIN_FREE_BYTES
                or self._free(self._cfg.state_dir) < MIN_FREE_BYTES):
            logger.warning("iX500 button scan refused: less than 500 MB free.")
            self._announce("failed")
            return
        self._announce("scan")
        folder = self._tmp / secrets.token_hex(8)
        ok = False
        try:
            folder.mkdir(parents=True)
            ok = self._scan_into(folder)
        except ScanBusyError:
            logger.warning("iX500 button scan refused: another scan is running.")
        except Exception:  # noqa: BLE001 - whatever happened, the person at the scanner hears it
            logger.exception("iX500 button scan failed")
        finally:
            self._cleanup(folder)
        self._announce("done" if ok else "failed")

    def _scan_into(self, folder: Path) -> bool:
        """True when a complete scan is in the tray."""
        name = datetime.fromtimestamp(self._clock()).strftime("Scan %Y-%m-%d %H.%M.pdf")
        result = self._trigger.trigger(Profile(
            name="Button", destination=str(folder), scanner=IX500_ID, color_mode="color", resolution=300, duplex=True,
            skip_ocr=True, split_on_blank=False, skip_blank_filter=False, format="pdf"))
        if not result.ok:
            logger.warning("iX500 button scan stopped: %s", result.message)
        added = 0
        for path in sorted(p for p in folder.glob("*.pdf") if p.is_file()):
            pages = page_count(path)
            if pages:  # anything else is kept by _cleanup
                self._store.add(path, name, pages, skip_ocr=False, languages=list(DEFAULT_LANGUAGES), source="ix500",
                                incomplete=not result.ok)
                added += 1
        if not added:
            logger.warning("iX500 button scan: nothing for the tray (%s)", result.message)
        return result.ok and added > 0

    def _cleanup(self, folder: Path) -> None:
        """Removes a scratch folder; a file still in it couldn't be added and is kept."""
        for leftover in list(folder.iterdir()) if folder.is_dir() else []:
            try:
                self._kept.mkdir(parents=True, exist_ok=True)
                target = self._kept / f"{secrets.token_hex(4)}-{leftover.name}"
                shutil.move(str(leftover), target)
                logger.warning("Kept a scan that could not be added to the tray: %s", target)
            except OSError:
                logger.exception("could not keep %s", leftover)
        try:
            folder.rmdir()
        except OSError:
            pass

    def sweep(self) -> None:
        """At start: what a crash or power cut left in the scratch folders."""
        for child in list(self._tmp.iterdir()) if self._tmp.is_dir() else []:
            if child.is_dir() and child != self._kept:
                self._cleanup(child)

    # -- thread -----------------------------------------------------------
    def start(self) -> None:
        self.sweep()

        def loop():
            while not self._stop.wait(self._interval):
                try:
                    self.poll_once()
                except Exception:  # noqa: BLE001 - never stop watching over one hiccup
                    logger.exception("iX500 button poll failed")
            self._poller_done.set()
            # A thread that has used SANE must not end (see ButtonCollector.start): park it.
            threading.Event().wait()
        self._thread = threading.Thread(target=loop, name="ix500-button", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._poller_done.wait(JOIN_SECONDS)
