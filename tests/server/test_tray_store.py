"""The tray shared with Dossiary Sync. The "hub" here moves files as ScanTray.remove/restore in dossiary-sync do."""
import json
import os
import shutil
import threading

import pytest
from PIL import Image

from scanix500.server import button_scans
from scanix500.server.button_scans import NoButtonScans, tray_store

NOW = 1_800_000_000.0
DAY = 24 * 3600


def pdf(path, width=60):
    Image.new("RGB", (width, 80)).save(path, "PDF")
    return path


def ocr(src, dst, languages):
    shutil.copyfile(src, dst)
    with open(dst, "ab") as f:
        f.write(b"% ocr")


@pytest.fixture
def root(tmp_path):
    (tmp_path / "tray" / "removed").mkdir(parents=True)
    return tmp_path / "tray"


def add(store, tmp_path, **kw):
    return store.add(pdf(tmp_path / "in.pdf"), "Scan.pdf", 1, skip_ocr=False, languages=["deu", "eng"],
                     **{"source": "ix500", **kw})


def move(root, name):
    os.replace(root / name, root / "removed" / name)


def names(folder):
    return sorted(p.name for p in folder.iterdir() if p.is_file())


def test_tray_never_expires(root, tmp_path):
    now = [NOW]
    store = tray_store(root, ocr=ocr, clock=lambda: now[0])
    sid = add(store, tmp_path)
    now[0] += 400 * DAY
    assert [e["id"] for e in store.list()] == [sid]
    assert store.run_next() is True and store.list()[0]["ocr"] == "done"


def test_tray_files_are_group_readable(root, tmp_path):
    old = os.umask(0o077)
    try:
        store = tray_store(root, ocr=ocr)
        sid = add(store, tmp_path)
        for _ in range(2):
            for ext in ("pdf", "json"):
                info = (root / f"{sid}.{ext}").stat()
                assert info.st_mode & 0o777 == 0o640 and info.st_gid == root.stat().st_gid
            store.run_next()
    finally:
        os.umask(old)


def test_fields(root, tmp_path):
    store = tray_store(root, ocr=ocr)
    sid = add(store, tmp_path, incomplete=True)
    store.run_next()
    meta = json.loads((root / f"{sid}.json").read_text())
    assert set(meta) == {"name", "pages", "created", "ocr", "languages", "source", "incomplete"}
    assert meta["source"] == "ix500" and meta["incomplete"] is True and meta["ocr"] == "done"
    plain = button_scans.ButtonScanStore(tmp_path / "old", ocr=ocr)
    sid = add(plain, tmp_path, source="")
    assert set(json.loads((tmp_path / "old" / f"{sid}.json").read_text())) == {"name", "pages", "created", "ocr", "languages"}


def test_restart_resumes_and_clears_leftovers(root, tmp_path):
    sid = add(tray_store(root, ocr=ocr), tmp_path)
    meta = json.loads((root / f"{sid}.json").read_text())
    (root / f"{sid}.json").write_text(json.dumps({**meta, "ocr": "running"}))
    for leftover in (f"{sid}.ocr.tmp", f"{'b' * 22}.add.tmp", "tmpabc.json.tmp"):
        (root / leftover).write_bytes(b"half")
    store = tray_store(root, ocr=ocr)
    assert names(root) == [f"{sid}.json", f"{sid}.pdf"]
    assert store.busy is True
    store.run_next()
    assert store.busy is False and store.list()[0]["ocr"] == "done"


def test_moved_away_during_ocr(root, tmp_path):
    def hub(src, dst, languages):
        ocr(src, dst, languages)
        move(root, src.stem + ".json"); move(root, src.name)
    store = tray_store(root, ocr=hub)
    sid = add(store, tmp_path)
    before = (root / f"{sid}.pdf").read_bytes()
    assert store.run_next() is True
    assert names(root) == [] and (root / "removed" / f"{sid}.pdf").read_bytes() == before
    assert store.list() == [] and store.busy is False


@pytest.mark.parametrize("pdf_first", [True, False])
def test_removed_while_the_result_is_put_in_place(root, tmp_path, monkeypatch, pdf_first):
    """The hub acts between the last look at the JSON and the PDF's replacement (its PDF moved already, or not yet)."""
    store = tray_store(root, ocr=ocr)
    sid = add(store, tmp_path)
    real = os.replace

    def replace(a, b):
        if str(a).endswith(".ocr.tmp"):
            real(root / f"{sid}.json", root / "removed" / f"{sid}.json")
            if pdf_first:
                real(root / f"{sid}.pdf", root / "removed" / f"{sid}.pdf")
        real(a, b)
    monkeypatch.setattr(button_scans.os, "replace", replace)
    store.run_next()
    if not pdf_first:  # the hub's second step must still find the PDF
        real(root / f"{sid}.pdf", root / "removed" / f"{sid}.pdf")
    assert names(root) == []
    assert names(root / "removed") == [f"{sid}.json", f"{sid}.pdf"]


@pytest.mark.parametrize("state", ["running", "done"])
def test_removed_while_the_state_is_written(root, tmp_path, monkeypatch, state):
    """The JSON written a moment too late must not bring the scan back."""
    store = tray_store(root, ocr=ocr)
    sid = add(store, tmp_path)
    real = os.replace

    def replace(a, b):
        if str(b).endswith(".json") and json.loads(open(a).read())["ocr"] == state:
            for ext in ("json", "pdf"):
                real(root / f"{sid}.{ext}", root / "removed" / f"{sid}.{ext}")
        real(a, b)
    monkeypatch.setattr(button_scans.os, "replace", replace)
    assert store.run_next() is True
    assert names(root) == [] and names(root / "removed") == [f"{sid}.json", f"{sid}.pdf"]


def test_restored_at_the_same_moment_stays(root, tmp_path, monkeypatch):
    """The hub's restore writes the JSON to the tray, then deletes the one in removed/."""
    store = tray_store(root, ocr=ocr)
    sid = add(store, tmp_path)
    twin = root / "removed" / f"{sid}.json"
    real = store._write_meta

    def write(scan_id, meta):
        real(scan_id, meta)
        if meta["ocr"] == "running":
            twin.write_text("{}")
            threading.Timer(0.02, twin.unlink).start()
    monkeypatch.setattr(store, "_write_meta", write)
    store.run_next()
    assert store.list()[0]["ocr"] == "done"


def test_a_missing_or_locked_folder_is_an_error(root, tmp_path):
    with pytest.raises(FileNotFoundError):
        tray_store(tmp_path / "none")
    assert not (tmp_path / "none").exists()
    if os.geteuid() != 0:
        root.chmod(0o500)
        try:
            with pytest.raises(PermissionError):
                tray_store(root)
        finally:
            root.chmod(0o700)


def test_helpers_see_an_empty_list():
    scans = NoButtonScans()
    assert scans.list() == [] and scans.get("a" * 22) is None and scans.delete("a" * 22) is False
