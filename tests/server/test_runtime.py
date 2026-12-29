import json
import ssl
import subprocess
import sys
import threading
import urllib.request

import pytest

from scanix500.menubar.bridge import RemoteOptions, ScanBusyError
from scanix500.menubar.fakes import FakeBackend
from scanix500.menubar.pairing import SharedWindowPairingStore
from scanix500.menubar.profiles import Profile
from scanix500.menubar.runner import ScanResult
from scanix500.server.button_pairing import ButtonPairing
from scanix500.server.config import ServerConfig
from scanix500.server.runtime import ButtonWatcher, ServerScanTrigger, start_remote_server
from scanix500.server.tls import certificate_sha256, generate_certificate, server_context

PROFILE = Profile(name="x", destination="/tmp")


def test_trigger_runs_one_scan_at_a_time():
    started, release = threading.Event(), threading.Event()
    def slow(profile):
        started.set(); release.wait(5)
        return ScanResult(True, False, "done", [])
    trigger = ServerScanTrigger(run=slow)
    t = threading.Thread(target=trigger.trigger, args=(PROFILE,)); t.start()
    started.wait(5)
    assert trigger.busy
    with pytest.raises(ScanBusyError):
        trigger.trigger(PROFILE)
    release.set(); t.join()
    assert not trigger.busy


def test_trigger_turns_a_crash_into_a_failed_result():
    def boom(profile): raise RuntimeError("scanner exploded")
    result = ServerScanTrigger(run=boom).trigger(PROFILE)
    assert not result.ok and "exploded" in result.message


def test_button_watcher_only_polls_while_a_request_waits():
    issued = []
    bp = ButtonPairing(lambda c: issued.append(c) or "tok")
    calls = []
    watcher = ButtonWatcher(bp, ServerScanTrigger(), resolve=lambda: "fujitsu:ix500",
                            pressed=lambda dev: calls.append(dev) or True)
    watcher.poll_once()
    assert calls == []  # nothing pending: the scanner isn't touched
    bp.request("Mac")
    watcher.poll_once()
    assert calls == ["fujitsu:ix500"] and issued == ["Mac"]


def test_server_answers_over_https_with_its_fingerprint(tmp_path):
    cfg = ServerConfig(port=0, name="raspberrypi", state_dir=tmp_path)
    generate_certificate(cfg.tls_dir, "raspberrypi")
    pairing = SharedWindowPairingStore(cfg.pairing_path, cfg.window_path)
    fp = certificate_sha256(cfg.cert_path)
    remote = RemoteOptions(fingerprint=fp, name=cfg.name, button_pairing=ButtonPairing(pairing.issue_token))
    httpd = start_remote_server(cfg, FakeBackend(), pairing, remote, server_context(cfg.cert_path, cfg.key_path))
    try:
        port = httpd.server_address[1]
        client = ssl.create_default_context(cafile=str(cfg.cert_path))
        client.check_hostname = False
        with urllib.request.urlopen(f"https://127.0.0.1:{port}/health", context=client) as resp:
            body = json.loads(resp.read())
        assert body["fingerprint"] == fp and body["remote"] is True
    finally:
        httpd.shutdown()


def test_server_package_never_imports_the_mac_app_libraries():
    code = ("import sys, scanix500.server.cli; "
            "print(any(m in sys.modules for m in ('rumps', 'AppKit', 'Foundation', 'objc')))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "False"


def test_button_watcher_reads_only_inside_the_trigger_lock():
    bp = ButtonPairing(lambda c: "tok")
    bp.request("Mac")
    trigger = ServerScanTrigger()
    held = []
    watcher = ButtonWatcher(bp, trigger, resolve=lambda: held.append(trigger.busy) or "dev",
                            pressed=lambda d: held.append(trigger.busy) or False)
    watcher.poll_once()
    assert held == [True, True]
    held.clear()
    with trigger.exclusive():  # lock taken elsewhere: skip the tick
        watcher.poll_once()
    assert held == []


def test_watcher_restarts_sane_after_every_hardware_access():
    # A server that keeps SANE initialised reads the iX500 through a stale USB handle once the scanner
    # has been unplugged or power-cycled, and pairing by button then times out until the service restarts.
    bp = ButtonPairing(lambda c: "tok")
    resets = []
    watcher = ButtonWatcher(bp, ServerScanTrigger(), resolve=lambda: "dev", pressed=lambda d: False,
                            reset=lambda: resets.append(1))
    watcher.poll_once()
    assert resets == []  # nothing pending: SANE isn't touched
    bp.request("Mac")
    watcher.poll_once()
    assert resets == [1]
    watcher.poll_once()
    assert resets == [1, 1]


def test_watcher_restarts_sane_when_the_scanner_cannot_be_found_or_read():
    bp = ButtonPairing(lambda c: "tok")
    bp.request("Mac")
    resets = []
    missing = ButtonWatcher(bp, ServerScanTrigger(), resolve=lambda: None, pressed=lambda d: True,
                            reset=lambda: resets.append("missing"))
    missing.poll_once()
    def broken(device): raise OSError("stale handle")
    failing = ButtonWatcher(bp, ServerScanTrigger(), resolve=lambda: "dev", pressed=broken,
                            reset=lambda: resets.append("failing"))
    with pytest.raises(OSError):
        failing.poll_once()
    assert resets == ["missing", "failing"]


def test_trigger_says_scanning_only_while_a_scan_runs():
    started, release = threading.Event(), threading.Event()
    def slow(profile):
        started.set(); release.wait(5)
        return ScanResult(True, False, "done", [])
    trigger = ServerScanTrigger(run=slow)
    assert not trigger.scanning
    with trigger.exclusive():  # a button read holds the lock but is no scan
        assert trigger.busy and not trigger.scanning
    t = threading.Thread(target=trigger.trigger, args=(PROFILE,)); t.start()
    started.wait(5)
    assert trigger.scanning
    release.set(); t.join()
    assert not trigger.scanning


def test_a_client_scan_waits_for_a_long_scanner_lookup(monkeypatch):
    # After the iX500 is switched on, finding it takes about 6 seconds. Opening it and scanning from Dossiary at once
    # must not fail with "busy".
    monkeypatch.setattr("scanix500.server.runtime.BUSY_WAIT_SECONDS", 0.05)
    trigger = ServerScanTrigger(run=lambda p: ScanResult(True, False, "done", []))
    taken, release = threading.Event(), threading.Event()
    def lookup():
        with trigger.exclusive():
            taken.set(); release.wait(5)
    t = threading.Thread(target=lookup); t.start()
    taken.wait(5)
    threading.Timer(0.3, release.set).start()
    assert trigger.trigger(PROFILE).ok
    t.join()
