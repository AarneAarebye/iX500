import json
import shutil
import threading
from pathlib import Path
from datetime import datetime, timezone

import pytest
from PIL import Image

from scanix500.pdf_builder import OcrFailed
from scanix500.server.button_scans import ID_RE, ButtonScanStore


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def make_pdf(path, width=60):
    Image.new("RGB", (width, 80)).save(path, "PDF")
    return path


def copy_ocr(calls=None):
    def ocr(src, dst, languages):
        if calls is not None:
            calls.append((src, dst, list(languages)))
        shutil.copyfile(src, dst)
        with open(dst, "ab") as f:
            f.write(b"\n% ocr\n")
    return ocr


def raising(exc):
    def ocr(src, dst, languages):
        raise exc
    return ocr


@pytest.fixture
def root(tmp_path):
    return tmp_path / "store"


def add(store, tmp_path, name="a.pdf", width=60, skip_ocr=False, languages=("deu", "eng")):
    return store.add(make_pdf(tmp_path / f"in-{name}", width), name, 1,
                     skip_ocr=skip_ocr, languages=list(languages))


def test_add_lists_pending(root, tmp_path):
    store = ButtonScanStore(root, ocr=copy_ocr(), clock=Clock())
    src = make_pdf(tmp_path / "in.pdf")
    size = src.stat().st_size
    sid = store.add(src, "Scan.pdf", 1, skip_ocr=False, languages=["eng"])
    assert ID_RE.match(sid)
    assert not src.exists()
    (entry,) = store.list()
    assert entry["id"] == sid and entry["name"] == "Scan.pdf" and entry["pages"] == 1
    assert entry["ocr"] == "pending" and entry["bytes"] == size
    assert store.waiting == 1


def test_skip_ocr_is_skipped(root, tmp_path):
    """A scan without OCR says so: the client (the Mac's Scan Helper) makes it searchable itself."""
    calls = []
    store = ButtonScanStore(root, ocr=copy_ocr(calls), clock=Clock())
    add(store, tmp_path, skip_ocr=True)
    assert store.list()[0]["ocr"] == "skipped"
    assert store.run_next() is False and calls == [], "nothing for the OCR worker"
    assert store.run_next() is False


def test_run_next_ocrs(root, tmp_path):
    calls = []
    store = ButtonScanStore(root, ocr=copy_ocr(calls), clock=Clock())
    sid = add(store, tmp_path, languages=("deu", "eng"))
    before = (root / f"{sid}.pdf").read_bytes()
    assert store.run_next() is True
    assert len(calls) == 1 and calls[0][2] == ["deu", "eng"]
    after = (root / f"{sid}.pdf").read_bytes()
    assert after == before + b"\n% ocr\n"
    entry = store.list()[0]
    assert entry["ocr"] == "done" and entry["bytes"] == len(after)
    assert store.run_next() is False
    assert not list(root.glob("*.tmp"))


def test_ocr_failed_keeps_pdf(root, tmp_path):
    store = ButtonScanStore(root, ocr=raising(OcrFailed("no")), clock=Clock())
    sid = add(store, tmp_path)
    before = (root / f"{sid}.pdf").read_bytes()
    assert store.run_next() is True
    assert (root / f"{sid}.pdf").read_bytes() == before
    assert store.list()[0]["ocr"] == "failed"
    assert store.run_next() is False


def test_other_exception_is_failed(root, tmp_path):
    store = ButtonScanStore(root, ocr=raising(RuntimeError("boom")), clock=Clock())
    add(store, tmp_path)
    assert store.run_next() is True
    assert store.list()[0]["ocr"] == "failed"


def test_get(root, tmp_path):
    store = ButtonScanStore(root, ocr=copy_ocr(), clock=Clock())
    sid = add(store, tmp_path)
    path, entry = store.get(sid)
    assert path == root / f"{sid}.pdf" and entry["id"] == sid
    assert store.get("x" * 22) is None
    assert store.get("../x") is None
    assert store.get("short") is None
    assert store.get("../" + "a" * 30) is None


def test_delete(root, tmp_path):
    store = ButtonScanStore(root, ocr=copy_ocr(), clock=Clock())
    sid = add(store, tmp_path)
    assert store.delete(sid) is True
    assert not (root / f"{sid}.pdf").exists() and not (root / f"{sid}.json").exists()
    assert store.delete(sid) is False
    assert store.delete("../x") is False
    assert store.list() == []


def test_oldest_first_and_created_iso(root, tmp_path):
    clock = Clock(1_000_000.0)
    store = ButtonScanStore(root, ocr=copy_ocr(), clock=clock)
    first = add(store, tmp_path, "one.pdf")
    clock.t += 50
    second = add(store, tmp_path, "two.pdf")
    entries = store.list()
    assert [e["id"] for e in entries] == [first, second]
    assert entries[0]["created"] == datetime.fromtimestamp(1_000_000.0, timezone.utc).isoformat()


def test_expiry(root, tmp_path):
    clock = Clock()
    store = ButtonScanStore(root, ocr=copy_ocr(), clock=clock, retention=100)
    sid = add(store, tmp_path)
    clock.t += 99
    assert len(store.list()) == 1
    clock.t += 2
    assert store.list() == []
    assert not (root / f"{sid}.pdf").exists() and not (root / f"{sid}.json").exists()


def test_restart_and_running_state(root, tmp_path):
    store = ButtonScanStore(root, ocr=copy_ocr(), clock=Clock())
    sid = add(store, tmp_path)
    meta = root / f"{sid}.json"
    data = json.loads(meta.read_text())
    data["ocr"] = "running"
    meta.write_text(json.dumps(data))
    again = ButtonScanStore(root, ocr=copy_ocr(), clock=Clock())
    assert [e["id"] for e in again.list()] == [sid]
    assert again.waiting == 1
    assert again.run_next() is True
    assert again.list()[0]["ocr"] == "done"


def test_incomplete_files_ignored(root, tmp_path):
    store = ButtonScanStore(root, ocr=copy_ocr(), clock=Clock())
    sid = add(store, tmp_path)
    (root / ("a" * 22 + ".json")).write_text(json.dumps(
        {"name": "x", "pages": 1, "created": "2026-01-01T00:00:00+00:00", "ocr": "done", "languages": []}))
    make_pdf(root / ("b" * 22 + ".pdf"))
    assert [e["id"] for e in store.list()] == [sid]
    assert store.get("a" * 22) is None and store.get("b" * 22) is None


def test_start_stop_worker(root, tmp_path):
    done = threading.Event()

    def ocr(src, dst, languages):
        shutil.copyfile(src, dst)
        done.set()

    store = ButtonScanStore(root, ocr=ocr, clock=Clock())
    store.start()
    try:
        sid = add(store, tmp_path)
        assert done.wait(5)
        for _ in range(100):
            if store.list()[0]["ocr"] == "done":
                break
            threading.Event().wait(0.05)
        assert store.list()[0]["ocr"] == "done" and store.list()[0]["id"] == sid
    finally:
        store.stop()


def test_add_across_filesystems(root, tmp_path, monkeypatch):
    import errno
    import os
    store = ButtonScanStore(root, ocr=copy_ocr(), clock=Clock())
    src = make_pdf(tmp_path / "in.pdf")
    original = src.read_bytes()
    real = os.replace
    copies = []
    real_copy = shutil.copyfile

    def fake_replace(a, b, *args, **kw):
        if Path(a).parent != root:  # a source outside the store is another filesystem
            raise OSError(errno.EXDEV, "cross-device")
        return real(a, b, *args, **kw)

    def spy_copy(a, b, *args, **kw):
        copies.append((a, b))
        return real_copy(a, b, *args, **kw)
    monkeypatch.setattr(os, "replace", fake_replace)
    monkeypatch.setattr(shutil, "copyfile", spy_copy)
    sid = store.add(src, "a.pdf", 1, skip_ocr=False, languages=[])
    assert copies and Path(copies[0][0]) == src
    path, entry = store.get(sid)
    assert path.read_bytes() == original and entry["bytes"] == len(original)
    assert not src.exists()


def test_add_meta_failure_keeps_source(root, tmp_path, monkeypatch):
    store = ButtonScanStore(root, ocr=copy_ocr(), clock=Clock())
    src = make_pdf(tmp_path / "in.pdf")

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(store, "_write_meta", boom)
    with pytest.raises(OSError):
        store.add(src, "a.pdf", 1, skip_ocr=False, languages=[])
    assert src.exists()
    assert list(root.iterdir()) == []


def test_finalization_failure_marks_failed_once(root, tmp_path, monkeypatch):
    import os
    calls = []
    store = ButtonScanStore(root, ocr=copy_ocr(calls), clock=Clock())
    sid = add(store, tmp_path)
    real = os.replace

    def fake(a, b, *args, **kw):
        if str(a).endswith(".ocr.tmp"):
            raise OSError("nope")
        return real(a, b, *args, **kw)
    monkeypatch.setattr(os, "replace", fake)
    assert store.run_next() is True
    assert store.list()[0]["ocr"] == "failed"
    assert not list(root.glob("*.ocr.tmp"))
    assert store.run_next() is False
    assert len(calls) == 1 and store.list()[0]["id"] == sid


def _blocked_ocr():
    started, release = threading.Event(), threading.Event()

    def ocr(src, dst, languages):
        shutil.copyfile(src, dst)
        started.set()
        release.wait(5)
    return ocr, started, release


def _run_in_thread(store):
    errors = []

    def go():
        try:
            store.run_next()
        except BaseException as e:  # noqa: BLE001
            errors.append(e)
    t = threading.Thread(target=go)
    t.start()
    return t, errors


def test_delete_during_ocr(root, tmp_path):
    ocr, started, release = _blocked_ocr()
    store = ButtonScanStore(root, ocr=ocr, clock=Clock())
    sid = add(store, tmp_path)
    t, errors = _run_in_thread(store)
    assert started.wait(5)
    assert store.delete(sid) is True
    release.set()
    t.join(5)
    assert not errors
    assert list(root.iterdir()) == []


def test_expiry_during_ocr(root, tmp_path):
    ocr, started, release = _blocked_ocr()
    clock = Clock()
    store = ButtonScanStore(root, ocr=ocr, clock=clock, retention=100)
    add(store, tmp_path)
    t, errors = _run_in_thread(store)
    assert started.wait(5)
    clock.t += 200
    release.set()
    t.join(5)
    assert not errors
    assert store.list() == []
    assert list(root.iterdir()) == []


def test_worker_survives_exception(root, tmp_path):
    store = ButtonScanStore(root, ocr=copy_ocr(), clock=Clock())
    real = store.run_next
    raised = threading.Event()

    def flaky():
        if not raised.is_set():
            raised.set()
            raise RuntimeError("worker boom")
        return real()
    store.run_next = flaky
    store.start()
    try:
        add(store, tmp_path)
        assert raised.wait(5)
        for _ in range(200):
            if store.list()[0]["ocr"] == "done":
                break
            threading.Event().wait(0.05)
        assert store.list()[0]["ocr"] == "done"
    finally:
        store.stop()
