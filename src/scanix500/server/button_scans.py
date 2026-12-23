"""The waiting list of finished button scans: PDFs kept on disk until a
client fetches and deletes them (or 30 days pass). One worker thread makes
them searchable.

`tray_store` is the same list in the folder shared with Dossiary Sync, the
tray of new scans on a hub. There nothing expires, and the hub takes a scan
out by moving its JSON and then its PDF to `removed/`, at any moment."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import secrets
import tempfile
import threading
import time
from collections.abc import Callable
from functools import partial
from datetime import datetime, timezone
from pathlib import Path

from scanix500.pdf_builder import ocr_pdf

logger = logging.getLogger(__name__)

ID_RE = re.compile(r"\A[A-Za-z0-9_-]{22,}\Z")
RETENTION_SECONDS = 30 * 24 * 3600
WORKER_WAIT_SECONDS = 5
TRAY_NICE = 10
_LEFTOVERS = ("*.add.tmp", "*.ocr.tmp", "*.json.tmp")  # what a killed process leaves in the tray
RESTORE_GAP_SECONDS = 0.1  # the hub's restore writes the JSON back just before it removes the one in removed/


class ButtonScanStore:
    def __init__(self, root: Path, ocr: Callable[[Path, Path, list[str]], None] = ocr_pdf,
                 clock: Callable[[], float] = time.time, retention: float | None = RETENTION_SECONDS,
                 shared: bool = False):
        self._root = Path(root)
        if not shared:  # the tray's folder is made by the package, with its group
            self._root.mkdir(parents=True, exist_ok=True)
        self._shared = shared
        self._removed = self._root / "removed"
        if shared:
            for pattern in _LEFTOVERS:
                for leftover in self._root.glob(pattern):
                    leftover.unlink(missing_ok=True)
        self._ocr = ocr
        self._clock = clock
        self._retention = retention
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._thread: threading.Thread | None = None
        self._stopping = False
        self._skip: set[str] = set()  # scans whose OCR bookkeeping failed; not retried in this process

    # -- file helpers (callers hold the lock) --
    def _pdf(self, scan_id: str) -> Path:
        return self._root / f"{scan_id}.pdf"

    def _meta(self, scan_id: str) -> Path:
        return self._root / f"{scan_id}.json"

    def _read_meta(self, scan_id: str) -> dict | None:
        if not ID_RE.match(scan_id) or not self._pdf(scan_id).is_file():
            return None
        try:
            meta = json.loads(self._meta(scan_id).read_text())
            created = datetime.fromisoformat(meta["created"]).timestamp()
            found = {"name": str(meta["name"]), "pages": int(meta["pages"]), "created": meta["created"],
                     "ocr": meta["ocr"], "languages": list(meta.get("languages", [])), "_ts": created}
            if meta.get("source"):
                found.update(source=str(meta["source"]), incomplete=bool(meta.get("incomplete")))
            return found
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _write_meta(self, scan_id: str, meta: dict) -> None:
        data = {k: meta[k] for k in ("name", "pages", "created", "ocr", "languages")}
        if meta.get("source"):
            data.update(source=meta["source"], incomplete=bool(meta.get("incomplete")))
        fd, tmp = tempfile.mkstemp(dir=self._root, suffix=".json.tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f)
            self._publish(Path(tmp), self._meta(scan_id))
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _publish(self, tmp: Path, target: Path) -> None:
        """Puts a finished file in its place, readable by the hub in the tray and on the disk before it shows."""
        if self._shared:
            os.chown(tmp, -1, self._root.stat().st_gid)
            os.chmod(tmp, 0o640)
            fd = os.open(tmp, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        os.replace(tmp, target)

    def _taken_out(self, scan_id: str) -> bool:
        """The hub moved the scan to removed/ (its JSON goes first)."""
        return self._shared and (self._removed / f"{scan_id}.json").exists()

    def _finish(self, scan_id: str, tmp: Path, ok: bool) -> None:
        """Puts the recognised PDF and the new state in place, unless the scan is gone (the lock doesn't stop the hub)."""
        current = self._read_meta(scan_id)
        if current is None or self._taken_out(scan_id):  # deleted meanwhile
            tmp.unlink(missing_ok=True)
            return
        if self._expired(current):  # expired meanwhile
            tmp.unlink(missing_ok=True)
            self._remove(scan_id)
            return
        if ok:
            self._publish(tmp, self._pdf(scan_id))
        tmp.unlink(missing_ok=True)
        if self._shared and not self._meta(scan_id).exists():
            self._drop_second_pdf(scan_id)
            return
        current["ocr"] = "done" if ok else "failed"
        self._write_state(scan_id, current)

    def _drop_second_pdf(self, scan_id: str) -> None:
        # Only when the hub has its PDF already. Otherwise it is about to move this one, and it is the only one.
        if (self._removed / f"{scan_id}.pdf").exists():
            self._pdf(scan_id).unlink(missing_ok=True)

    def _write_state(self, scan_id: str, meta: dict) -> bool:
        """A new state for a listed scan. False when the hub took the scan out at the same moment: then the JSON just
        written must not bring it back."""
        self._write_meta(scan_id, meta)
        if not self._taken_out(scan_id):
            return True
        time.sleep(RESTORE_GAP_SECONDS)
        if not self._taken_out(scan_id):
            return True  # it was being restored
        self._meta(scan_id).unlink(missing_ok=True)
        self._drop_second_pdf(scan_id)
        return False

    def _expired(self, meta: dict) -> bool:
        return self._retention is not None and self._clock() - meta["_ts"] > self._retention

    def _remove(self, scan_id: str) -> None:
        self._meta(scan_id).unlink(missing_ok=True)
        self._pdf(scan_id).unlink(missing_ok=True)

    def _ids(self) -> list[str]:
        return [p.stem for p in self._root.glob("*.json") if ID_RE.match(p.stem)]

    def _entry(self, scan_id: str, meta: dict) -> dict:
        ocr = "pending" if meta["ocr"] == "running" else meta["ocr"]
        return {"id": scan_id, "name": meta["name"], "pages": meta["pages"],
                "bytes": self._pdf(scan_id).stat().st_size, "created": meta["created"], "ocr": ocr}

    def _entries(self) -> list[tuple[float, dict, dict]]:
        found = []
        for scan_id in self._ids():
            meta = self._read_meta(scan_id)
            if meta is None:
                continue
            if self._expired(meta):
                self._remove(scan_id)
                continue
            try:
                found.append((meta["_ts"], self._entry(scan_id, meta), meta))
            except OSError:
                continue
        found.sort(key=lambda t: (t[0], t[1]["id"]))
        return found

    # -- public API --
    def add(self, pdf_path: Path, name: str, pages: int, *, skip_ocr: bool, languages: list[str],
            source: str = "", incomplete: bool = False) -> str:
        with self._lock:
            scan_id = secrets.token_urlsafe(16)
            while not ID_RE.match(scan_id) or self._pdf(scan_id).exists():
                scan_id = secrets.token_urlsafe(16)
            tmp = self._root / f"{scan_id}.add.tmp"
            try:
                shutil.copyfile(pdf_path, tmp)  # copy, not move: works across filesystems
                self._publish(tmp, self._pdf(scan_id))  # the PDF first, then the JSON that makes it visible
                created = datetime.fromtimestamp(self._clock(), timezone.utc).isoformat()
                self._write_meta(scan_id, {"name": name, "pages": pages, "created": created,
                                           "ocr": "skipped" if skip_ocr else "pending", "languages": list(languages),
                                           "source": source, "incomplete": incomplete})
            except BaseException:
                tmp.unlink(missing_ok=True)
                self._remove(scan_id)
                raise
            try:
                Path(pdf_path).unlink()
            except OSError:
                logger.warning("could not remove the source of a stored button scan", exc_info=True)
            self._cond.notify_all()
            return scan_id

    def list(self) -> list[dict]:
        with self._lock:
            return [e for _, e, _ in self._entries()]

    def get(self, scan_id: str) -> tuple[Path, dict] | None:
        if not isinstance(scan_id, str) or not ID_RE.match(scan_id):
            return None
        with self._lock:
            for _, entry, _ in self._entries():
                if entry["id"] == scan_id:
                    return self._pdf(scan_id), entry
            return None

    def delete(self, scan_id: str) -> bool:
        if not isinstance(scan_id, str) or not ID_RE.match(scan_id):
            return False
        with self._lock:
            if not self._meta(scan_id).exists() and not self._pdf(scan_id).exists():
                return False
            self._remove(scan_id)
            return True

    @property
    def waiting(self) -> int:
        with self._lock:
            return len(self._entries())

    @property
    def busy(self) -> bool:
        """A scan waits for its text, or is getting it."""
        with self._lock:
            return self._has_pending()

    def _has_pending(self) -> bool:
        return any(m["ocr"] in ("pending", "running") and e["id"] not in self._skip
                   for _, e, m in self._entries())

    def run_next(self) -> bool:
        with self._lock:
            job = next(((e["id"], m) for _, e, m in self._entries()
                        if m["ocr"] in ("pending", "running") and e["id"] not in self._skip), None)
            if job is None:
                return False
            scan_id, meta = job
            source, tmp = self._pdf(scan_id), self._root / f"{scan_id}.ocr.tmp"
            meta["ocr"] = "running"
            try:
                if not self._write_state(scan_id, meta):
                    return True
            except OSError:
                logger.warning("could not mark a button scan as running", exc_info=True)
                self._skip.add(scan_id)
                return True
        ok = False
        try:
            self._ocr(source, tmp, list(meta["languages"]))
            ok = tmp.is_file()
        except Exception:  # noqa: BLE001 - OcrFailed or anything else: keep the PDF as it is
            logger.warning("OCR of a button scan failed", exc_info=True)
        with self._lock:
            try:
                self._finish(scan_id, tmp, ok)
            except OSError:
                logger.warning("could not finish OCR bookkeeping of a button scan", exc_info=True)
                tmp.unlink(missing_ok=True)
                self._skip.add(scan_id)
                try:
                    current = self._read_meta(scan_id)
                    if current is not None and not self._taken_out(scan_id):
                        current["ocr"] = "failed"
                        self._write_state(scan_id, current)
                except OSError:
                    logger.warning("could not mark a button scan as failed", exc_info=True)
        return True

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stopping = False
            self._thread = threading.Thread(target=self._work, name="button-scan-ocr", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            thread = self._thread
            self._stopping = True
            self._cond.notify_all()
        if thread is not None:
            thread.join(timeout=10)
            if not thread.is_alive():
                with self._lock:
                    if self._thread is thread:
                        self._thread = None

    def _work(self) -> None:
        while True:
            with self._lock:
                if self._stopping:
                    return
            try:
                did = self.run_next()
            except Exception:  # noqa: BLE001 - the worker must survive
                logger.exception("button scan worker error")
                did = False
            if did:
                continue
            with self._cond:
                if self._stopping:
                    return
                if self._has_pending():
                    continue
                self._cond.wait(WORKER_WAIT_SECONDS)


def tray_store(folder: Path, **kwargs) -> ButtonScanStore:
    """The tray shared with Dossiary Sync. Raises OSError when the package's folder is missing or not writable."""
    folder = Path(folder)
    if not folder.is_dir():
        raise FileNotFoundError(f"{folder} is missing (sudo dpkg-reconfigure scanix500-server makes it)")
    if not os.access(folder, os.W_OK | os.X_OK):
        raise PermissionError(f"{folder} is not writable for this service")
    kwargs.setdefault("ocr", partial(ocr_pdf, nice=TRAY_NICE))
    return ButtonScanStore(folder, retention=None, shared=True, **kwargs)


class NoButtonScans:
    """What Scan Helpers see while the scans go to the tray: an empty list, so that none takes a scan out of it."""
    announced = False

    def list(self) -> list[dict]:
        return []

    def get(self, scan_id: str) -> None:
        return None

    def delete(self, scan_id: str) -> bool:
        return False
