import json
import threading
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image

from scanix500.menubar.profiles import Profile
from scanix500.menubar.runner import ScanResult
from scanix500.scanners import IX500_ID
from scanix500.server.button_events import ButtonEvents
from scanix500.server.button_pairing import ButtonPairing
from scanix500.server.button_scans import tray_store
from scanix500.server.buttons import RESOLVE_RETRY_TICKS, SETTLE_TICKS
from scanix500.server.config import ServerConfig
from scanix500.server.ix500_button import IX500Button
from scanix500.server.runtime import ServerScanTrigger

USB = {(0x04C5, 0x132B)}
MB = 1024 * 1024


class Rig:
    def __init__(self, tmp_path, reads=(), usb=USB, free=10**10, pages=2, partial=False):
        self.tmp, self.usb, self.free = tmp_path, usb, free
        self.pages, self.partial = pages, partial
        self.reads = list(reads)
        self.calls, self.profiles, self.issued, self.heard = [], [], [], []
        self.device = "fujitsu:dev"
        tray = tmp_path / "tray"
        (tray / "removed").mkdir(parents=True)
        self.cfg = ServerConfig(port=1, name="x", state_dir=tmp_path / "state", scans_to="tray", tray_path=tray)
        self.cfg.state_dir.mkdir()
        self.trigger = ServerScanTrigger(run=self._run)
        self.store = tray_store(tray, ocr=lambda a, b, c: Path(b).write_bytes(Path(a).read_bytes()))
        self.pairing = ButtonPairing(lambda client: self.issued.append(client) or "tok")
        self.events = ButtonEvents()
        record = self.events.record
        self.events.record = lambda name: (self.heard.append(name), record(name))
        self.button = IX500Button(self.pairing, self.trigger, self.store, self.cfg, usb=lambda: self.usb,
                                  resolve=self._resolve, pressed=self._pressed,
                                  reset=lambda: self.calls.append("reset"), events=self.events,
                                  free=lambda path: self.free,
                                  clock=lambda: datetime(2026, 12, 27, 18, 42, 30).timestamp())

    def _resolve(self):
        assert self.trigger.busy  # never beside a scan or the 8800F's poller
        self.calls.append("resolve")
        return self.device

    def _pressed(self, device):
        assert self.trigger.busy
        self.calls.append("read")
        value = self.reads.pop(0) if self.reads else False
        if isinstance(value, Exception):
            raise value
        return value

    def _run(self, profile):
        self.profiles.append(profile)
        if not self.pages:
            return ScanResult(ok=True, partial=False, message="No pages scanned.", output_paths=[])
        out = Path(profile.destination) / "scan.pdf"
        images = [Image.new("RGB", (60, 80)) for _ in range(self.pages)]
        images[0].save(out, "PDF", save_all=True, append_images=images[1:])
        return ScanResult(ok=not self.partial, partial=self.partial, message="", output_paths=[str(out)])

    def tick(self, n=1):
        for _ in range(n):
            self.button.poll_once()

    def scratch(self):
        root = self.cfg.state_dir / "ix500-tmp"
        return [p for p in root.iterdir() if p.name != "kept"] if root.is_dir() else []

    def kept(self):
        return list((self.cfg.state_dir / "ix500-tmp" / "kept").glob("*.pdf"))


def test_off_usb_the_scanner_is_never_opened_and_a_new_one_is_looked_up_again(tmp_path):
    r = Rig(tmp_path, usb=set())
    r.tick(3)
    assert r.calls == []
    r.usb = USB
    r.tick(SETTLE_TICKS)
    assert r.calls == []  # just switched on: left alone for a moment
    r.tick(2)
    assert r.calls == ["resolve", "read", "reset", "read", "reset"]
    r.usb = set()
    r.tick()
    r.usb = USB
    r.tick(SETTLE_TICKS + 1)
    assert r.calls[5:] == ["resolve", "read", "reset"]


def test_a_press_scans_the_feeder_into_the_tray(tmp_path):
    r = Rig(tmp_path, [True])
    r.tick()
    (profile,) = r.profiles
    assert profile == Profile(name="Button", destination=profile.destination, scanner=IX500_ID, color_mode="color",
                              resolution=300, duplex=True, skip_ocr=True, split_on_blank=False,
                              skip_blank_filter=False, format="pdf")
    (entry,) = r.store.list()
    assert (entry["name"], entry["pages"], entry["ocr"]) == ("Scan 2026-12-27 18.42.pdf", 2, "pending")
    meta = json.loads((r.cfg.tray_path / f"{entry['id']}.json").read_text())
    assert meta["source"] == "ix500" and meta["incomplete"] is False and meta["languages"] == ["deu", "eng"]
    assert r.heard == ["ready", "scan", "done"]
    assert r.scratch() == [] and r.kept() == []


def test_a_held_button_scans_once_and_the_next_press_again(tmp_path):
    r = Rig(tmp_path, [True, True, True, False, True])
    r.tick(3)
    assert len(r.profiles) == 1
    r.tick(2)
    assert len(r.profiles) == 2


def test_a_press_pairs_a_waiting_computer_and_does_not_scan(tmp_path):
    r = Rig(tmp_path, [True, True, False, True])
    r.pairing.request("Mac")
    r.tick(2)  # still held after the pairing: no scan either
    assert r.issued == ["Mac"] and r.profiles == []
    r.tick(2)
    assert len(r.profiles) == 1


def test_a_paper_jam_keeps_the_pages_as_incomplete(tmp_path):
    r = Rig(tmp_path, [True], partial=True)
    r.tick()
    (entry,) = r.store.list()
    assert json.loads((r.cfg.tray_path / f"{entry['id']}.json").read_text())["incomplete"] is True
    assert r.heard == ["ready", "scan", "failed"]


def test_no_paper_leaves_nothing_and_says_so(tmp_path):
    r = Rig(tmp_path, [True], pages=0)
    r.tick()
    assert r.store.list() == [] and r.heard == ["ready", "scan", "failed"] and r.scratch() == []


def test_below_500_mb_nothing_is_scanned(tmp_path):
    r = Rig(tmp_path, [True, False, True], free=499 * MB)
    r.tick()
    assert r.profiles == [] and r.heard == ["ready", "failed"]
    r.free = 500 * MB
    r.tick(2)
    assert len(r.profiles) == 1


def test_a_pdf_the_tray_refuses_is_kept(tmp_path, monkeypatch):
    r = Rig(tmp_path, [True])
    monkeypatch.setattr(r.store, "add", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
    r.tick()
    assert len(r.kept()) == 1 and r.scratch() == [] and r.heard == ["ready", "scan", "failed"]


def test_a_start_keeps_what_a_power_cut_left(tmp_path):
    r = Rig(tmp_path)
    left = r.cfg.state_dir / "ix500-tmp" / "abc"
    left.mkdir(parents=True)
    (left / "scan.pdf").write_bytes(b"%PDF-half")
    r.button.sweep()
    assert len(r.kept()) == 1 and r.scratch() == []


def test_a_running_scan_is_left_alone(tmp_path):
    r = Rig(tmp_path, [True])
    r.trigger._scanning = True
    r.tick()
    assert r.calls == []


def test_a_short_read_of_the_other_scanner_does_not_swallow_the_press(tmp_path):
    r = Rig(tmp_path, [True])
    taken, release = threading.Event(), threading.Event()

    def other():
        with r.trigger.exclusive():
            taken.set()
            release.wait(5)
    t = threading.Thread(target=other)
    t.start()
    taken.wait(5)
    threading.Timer(0.1, release.set).start()
    r.tick()
    t.join()
    assert len(r.profiles) == 1


def test_a_scanner_sane_does_not_list_yet_is_retried_later(tmp_path):
    r = Rig(tmp_path)
    r.device = None
    r.tick(1 + RESOLVE_RETRY_TICKS)
    assert r.calls == ["resolve", "reset"]  # a lookup takes seconds, so not on every tick
    r.device = "fujitsu:dev"
    r.tick()
    assert r.calls[2:] == ["resolve", "read", "reset"]


def test_a_failing_read_looks_the_scanner_up_again(tmp_path):
    r = Rig(tmp_path, [OSError("stale handle"), False])
    with pytest.raises(OSError):
        r.tick()
    assert r.calls == ["resolve", "read", "reset"]
    r.tick()
    assert r.calls[3:] == ["resolve", "read", "reset"]


def test_ready_sounds_once_the_button_can_be_read_and_again_after_the_next_switch_on(tmp_path):
    r = Rig(tmp_path, usb=set())
    r.tick()
    r.usb = USB
    r.tick(SETTLE_TICKS)
    assert r.heard == []  # just switched on, not readable yet
    r.tick(3)
    assert r.heard == ["ready"]
    r.usb = set()
    r.tick()
    r.usb = USB
    r.tick(SETTLE_TICKS + 2)
    assert r.heard == ["ready", "ready"]


def test_ready_waits_for_a_read_that_works_and_is_not_repeated(tmp_path):
    r = Rig(tmp_path, reads=[OSError("gone"), False, OSError("gone"), False])
    with pytest.raises(OSError):
        r.tick()
    assert r.heard == []
    r.tick()
    assert r.heard == ["ready"]
    with pytest.raises(OSError):
        r.tick()
    r.tick()
    assert r.heard == ["ready"]


def test_start_and_stop(tmp_path):
    r = Rig(tmp_path)
    r.button = IX500Button(r.pairing, r.trigger, r.store, r.cfg, usb=lambda: set(), interval=0.01)
    r.button.start()
    r.button.stop()
    assert r.button._poller_done.is_set()
