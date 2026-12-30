import re
from pathlib import Path

DEB = Path(__file__).resolve().parent.parent / "packaging" / "debian"
DLL = "/etc/scanix500/sane.d/dll.conf"


def test_dll_conf_lists_exactly_the_needed_backends():
    lines = [l.strip() for l in (DEB / "sane.d" / "dll.conf").read_text().splitlines()]
    backends = [l for l in lines if l and not l.startswith("#")]
    assert backends == ["fujitsu", "epjitsu", "pixma"]
    assert lines[0].startswith("#")


def test_unit_sets_sane_config_dir_with_trailing_colon():
    unit = (DEB / "scanix500-server.service").read_text()
    assert re.search(r"^Environment=SANE_CONFIG_DIR=/etc/scanix500/sane\.d:$", unit, re.M)


def test_dll_conf_is_a_conffile():
    assert DLL in (DEB / "conffiles").read_text().split()


def test_wrappers_export_sane_config_dir_only_when_unset():
    for name in ("scanix500.sh", "scanix500-server.sh"):
        text = (DEB / name).read_text()
        assert ': "${SANE_CONFIG_DIR:=/etc/scanix500/sane.d:}"' in text, name
        assert "export SANE_CONFIG_DIR" in text, name
        assert "unset SANE_CONFIG_DIR" not in text and "env -i" not in text


def test_build_script_installs_the_file():
    text = (DEB / "build-deb.sh").read_text()
    assert "sane.d/dll.conf" in text and 'etc/scanix500/sane.d"' in text


def test_scan_subprocess_inherits_the_environment():
    src = (Path(__file__).resolve().parent.parent / "src/scanix500/menubar/runner.py").read_text()
    call = re.search(r"subprocess\.run\([^\n]*\)", src).group(0)
    assert "env=" not in call


# --- scanix500-beep (sound from the Pi) ---

import os
import stat
import subprocess
import struct
import sys
import wave

BEEP = DEB / "scanix500-beep.sh"
SOUNDS = DEB / "sounds"


def test_beep_script_is_executable_and_parses():
    assert BEEP.is_file() and BEEP.stat().st_mode & stat.S_IXUSR
    subprocess.run(["sh", "-n", str(BEEP)], check=True)


def test_build_script_installs_beep_and_sounds():
    text = (DEB / "build-deb.sh").read_text()
    assert "usr/bin/scanix500-beep" in text
    assert "usr/share/scanix500/sounds" in text
    assert all(name in text for name in ("press.wav", "finish.wav", "failed.wav", "ready.wav"))


def test_postinst_adds_service_user_to_audio():
    assert "adduser scanix500 audio" in (DEB / "postinst").read_text()


def test_control_depends_on_alsa_utils():
    depends = re.search(r"^Depends:.*$", (DEB / "control.in").read_text(), re.M).group(0)
    assert "alsa-utils" in depends


def test_server_conf_documents_feedback_command():
    assert "# button_feedback_command = /usr/bin/scanix500-beep" in (DEB / "server.conf").read_text()


def test_wav_files_are_valid_and_differ():
    for name in ("press.wav", "finish.wav", "failed.wav", "ready.wav"):
        with wave.open(str(SOUNDS / name)) as w:
            assert w.getnchannels() == 1 and w.getsampwidth() == 2
            assert w.getframerate() in (22050, 44100)
            assert 0.05 <= w.getnframes() / w.getframerate() <= 1.0
    assert len({(SOUNDS / n).read_bytes() for n in ("press.wav", "finish.wav", "failed.wav", "ready.wav")}) == 4


def _tones(path: Path) -> list[int]:
    """The frequency (Hz) of each tone in a sound, from its zero crossings; silence separates tones unless they change pitch."""
    with wave.open(str(path)) as w:
        rate, data = w.getframerate(), w.readframes(w.getnframes())
    samples = struct.unpack(f"<{len(data) // 2}h", data)
    step, tones = rate // 50, []  # 20 ms
    for i in range(0, len(samples) - step, step):
        part = samples[i:i + step]
        crossings = [k for k in range(1, step) if (part[k - 1] < 0) != (part[k] < 0)]
        if min(max(map(abs, part[:step // 2])), max(map(abs, part[step // 2:]))) > 12000 and len(crossings) > 2:
            tones.append(round((len(crossings) - 1) * rate / (2 * (crossings[-1] - crossings[0]))))
    return tones


def test_every_tone_is_high_enough_for_a_computers_own_speaker():
    # A Mac mini's built-in speaker plays 880 Hz but was silent at 220 and 660 Hz (heard on the hub, 2026-12-30).
    for name in ("press.wav", "finish.wav", "failed.wav", "ready.wav"):
        tones = _tones(SOUNDS / name)
        assert tones and min(tones) > 850, (name, tones)


def test_make_sounds_makes_every_shipped_sound(tmp_path):
    script = DEB.parent.parent / "scripts" / "make-sounds.py"
    copy = tmp_path / "scripts" / "make-sounds.py"
    copy.parent.mkdir()
    copy.write_bytes(script.read_bytes())
    subprocess.run([sys.executable, str(copy)], check=True)
    made = tmp_path / "packaging" / "debian" / "sounds"
    assert {p.name: p.read_bytes() for p in made.iterdir()} == {p.name: p.read_bytes() for p in SOUNDS.glob("*.wav")}


def _run_beep(tmp_path, *args, aplay_body='[ "$1" = -l ] && exit 0; printf "%s\\n" "$*" >> "$LOG"', with_aplay=True):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    log = tmp_path / "aplay.log"
    if with_aplay:
        fake = bindir / "aplay"
        fake.write_text(f"#!/bin/sh\n{aplay_body}\n")
        fake.chmod(0o755)
    env = {
        "PATH": f"{bindir}:/usr/bin:/bin" if with_aplay else str(bindir),
        "LOG": str(log),
        "SCANIX500_SOUNDS": str(SOUNDS),
    }
    r = subprocess.run(["/bin/sh", str(BEEP), *args], env=env, capture_output=True)
    return r, (log.read_text().splitlines() if log.exists() else [])


def test_beep_plays_press_for_buttons(tmp_path):
    r, calls = _run_beep(tmp_path, "color")
    assert r.returncode == 0
    assert calls == [f"-q {SOUNDS}/press.wav"]


def test_beep_plays_finish(tmp_path):
    _, calls = _run_beep(tmp_path, "finish")
    assert calls == [f"-q {SOUNDS}/finish.wav"]


def test_beep_for_the_ix500s_button(tmp_path):
    _run_beep(tmp_path, "scan")
    _, calls = _run_beep(tmp_path, "failed")
    assert calls == [f"-q {SOUNDS}/press.wav", f"-q {SOUNDS}/failed.wav"]


def test_beep_for_the_ix500_ready_and_done(tmp_path):
    _run_beep(tmp_path, "ready")
    _, calls = _run_beep(tmp_path, "done")
    assert calls == [f"-q {SOUNDS}/ready.wav", f"-q {SOUNDS}/finish.wav"]


def test_beep_passes_device(tmp_path):
    _, calls = _run_beep(tmp_path, "-D", "plughw:1,0", "bw")
    assert calls == [f"-q -D plughw:1,0 {SOUNDS}/press.wav"]


def test_beep_unknown_button_plays_press(tmp_path):
    _, calls = _run_beep(tmp_path, "banana")
    assert calls == [f"-q {SOUNDS}/press.wav"]


def test_beep_never_fails(tmp_path):
    r, _ = _run_beep(tmp_path, "color", with_aplay=False)
    assert r.returncode == 0
    r, _ = _run_beep(tmp_path, "color", aplay_body="exit 3")
    assert r.returncode == 0


def test_beep_shows_aplay_errors_but_exits_zero(tmp_path):
    r, _ = _run_beep(tmp_path, "color", aplay_body='[ "$1" = -l ] && exit 0; echo "no such device" >&2; exit 1')
    assert r.returncode == 0
    assert b"no such device" in r.stderr


def test_beep_dash_alone_exits_zero(tmp_path):
    r, _ = _run_beep(tmp_path, "-D")
    assert r.returncode == 0


def test_beep_autodetects_headphones(tmp_path):
    body = '[ "$1" = -l ] && { echo "card 2: Headphones [bcm2835 Headphones]"; exit 0; }; printf "%s\\n" "$*" >> "$LOG"'
    _, calls = _run_beep(tmp_path, "color", aplay_body=body)
    assert calls == [f"-q -D plughw:CARD=Headphones {SOUNDS}/press.wav"]


def test_beep_env_device_wins(tmp_path):
    body = '[ "$1" = -l ] && { echo Headphones; exit 0; }; printf "%s\\n" "$*" >> "$LOG"'
    bindir = tmp_path / "bin"; bindir.mkdir()
    fake = bindir / "aplay"; fake.write_text(f"#!/bin/sh\n{body}\n"); fake.chmod(0o755)
    log = tmp_path / "l"
    env = {"PATH": f"{bindir}:/usr/bin:/bin", "LOG": str(log), "SCANIX500_SOUNDS": str(SOUNDS),
           "SCANIX500_BEEP_DEVICE": "plughw:3,0"}
    subprocess.run(["/bin/sh", str(BEEP), "bw"], env=env, check=True)
    assert log.read_text().splitlines() == [f"-q -D plughw:3,0 {SOUNDS}/press.wav"]


def test_package_files_are_readable_whatever_the_checkout_says(tmp_path):
    """0.12.0's first build: a 0600 __init__.py in the checkout went into the package, owned by root, and
    scanix500-server (user scanix500) crashed at import. build-deb.sh sets the modes itself."""
    import shutil
    import stat
    import subprocess
    if shutil.which("dpkg-deb") is None:
        import pytest
        pytest.skip("needs dpkg-deb")
    root = Path(__file__).resolve().parents[1]
    copy = tmp_path / "repo"
    shutil.copytree(root, copy, ignore=shutil.ignore_patterns(".git", ".venv", "dist", "__pycache__"))
    (copy / "src" / "scanix500" / "__init__.py").chmod(0o600)
    out = subprocess.run(["sh", str(copy / "packaging" / "debian" / "build-deb.sh")], capture_output=True, text=True,
                         check=True).stdout.strip()
    listing = subprocess.run(["dpkg-deb", "-c", out], capture_output=True, text=True, check=True).stdout
    modes = {line.split()[-1]: line.split()[0] for line in listing.splitlines()}
    assert modes["./usr/lib/scanix500/scanix500/__init__.py"] == "-rw-r--r--"
    assert all(m[7] == "r" for m in modes.values()), [p for p, m in modes.items() if m[7] != "r"]
    assert modes["./usr/bin/scanix500-server"] == "-rwxr-xr-x"


# --- the tray shared with dossiary-sync (0.14.0) ---

def test_the_package_makes_the_tray_and_never_deletes_it():
    postinst = (DEB / "postinst").read_text()
    assert "install -d -o root -g dossiary-scans -m 2770 /var/lib/dossiary-scans /var/lib/dossiary-scans/removed" in postinst
    assert "adduser scanix500 dossiary-scans" in postinst
    deletes = [l for l in (DEB / "postrm").read_text().splitlines() if "rm -" in l]
    assert deletes and not any("dossiary-scans" in l for l in deletes)
    unit = (DEB / "scanix500-server.service").read_text()
    assert re.search(r"^ReadWritePaths=-/var/lib/dossiary-scans$", unit, re.M)
