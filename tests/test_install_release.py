"""install-release.sh with a fake Homebrew Python, brew and launchctl, in a
temp install location: the held cases, the install, the busy check and the
rollback. The real run (a real venv from real wheels, a real LaunchAgent) is
checked by hand on the Mac."""
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "install-release.sh"
REAL_PY = sys.executable

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _exe(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + body)
    path.chmod(0o755)


def _stamp(dt=None) -> str:
    return (dt or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Rig:
    def __init__(self, tmp: Path, version="0.12.0", arch="arm64", py="3.13"):
        self.tmp, self.version = tmp, version
        self.release = tmp / "release"
        (self.release / "wheels").mkdir(parents=True)
        shutil.copy(SCRIPT, self.release / "install-release.sh")
        (self.release / "RELEASE").write_text(f"version={version}\nref=v{version}\narch={arch}\npython={py}\n")
        self.install = tmp / "install"
        self.idle = tmp / "support" / "idle.json"
        self.calls = tmp / "launchctl-calls"
        bin_dir = tmp / "bin"
        self.missing = ""
        _exe(bin_dir / "brew", 'if [ "$1" = list ] && [ "$3" = "$FAKE_MISSING" ]; then exit 1; fi\n'
                               'if [ "$1" = --prefix ]; then echo /nonexistent; fi\nexit 0\n')
        # The venv's tools: pip records, scanix500 reports $FAKE_REPORTED, python loads sane.
        venv_tools = (
            'mkdir -p "$3/bin"\n'
            f'printf \'#!/bin/bash\\necho "$@" >> "{tmp}/pip-calls"; exit ${{FAKE_PIP_STATUS:-0}}\\n\' > "$3/bin/pip"\n'
            'printf \'#!/bin/bash\\necho "scanix500 ${FAKE_REPORTED}"\\n\' > "$3/bin/scanix500"\n'
            'printf \'#!/bin/bash\\nexit 0\\n\' > "$3/bin/python"\n'
            'printf \'#!/bin/bash\\nexit 0\\n\' > "$3/bin/scanix500-menubar"\n'
            'chmod +x "$3"/bin/*\n'
        )
        _exe(bin_dir / "python3",
             'if [ "$1" = -m ] && [ "$2" = venv ]; then\n' + venv_tools + 'exit 0\nfi\n'
             'if [ "$1" = -c ]; then echo "$FAKE_PY"; exit 0; fi\n'
             f'exec "{REAL_PY}" "$@"\n')
        # bootstrap starts "the app": it writes the idle file naming the linked environment's version.
        _exe(bin_dir / "launchctl",
             f'echo "$@" >> "{self.calls}"\n'
             'if [ "$1" = bootstrap ]; then\n'
             '  [ "$FAKE_START" = fail ] && exit 0\n'
             f'  v=$(basename "$(readlink "{self.install}/venv")"); v=${{v%%-*}}\n'
             f'  mkdir -p "{self.idle.parent}"\n'
             f'  printf \'{{"at": "%s", "version": "%s", "scanning": false, "collecting": false}}\' '
             f'"$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$v" > "{self.idle}"\n'
             'fi\nexit 0\n')
        self.env = dict(
            os.environ,
            SCANIX500_INSTALL_DIR=str(self.install),
            SCANIX500_AGENT_DIR=str(tmp / "agents"),
            SCANIX500_LOG=str(tmp / "logs" / "scanix500.log"),
            SCANIX500_BIN_LINK=str(tmp / "link" / "scanix500"),
            SCANIX500_IDLE_FILE=str(self.idle),
            SCANIX500_HEALTH_WAIT="2",
            SCANIX500_MACHINE="arm64",
            LAUNCHCTL=str(bin_dir / "launchctl"),
            BREW=str(bin_dir / "brew"),
            PYTHON=str(bin_dir / "python3"),
            FAKE_PY="3.13",
            FAKE_REPORTED=version,
            FAKE_MISSING="",
            FAKE_START="",
        )

    def run(self, **env):
        return subprocess.run(["bash", str(self.release / "install-release.sh")],
                              env={**self.env, **env}, capture_output=True, text=True)

    def busy(self, **fields):
        self.idle.parent.mkdir(parents=True, exist_ok=True)
        self.idle.write_text(json.dumps({"at": _stamp(), "version": "0.11.5", "scanning": False,
                                         "collecting": False, **fields}))

    def envs(self):
        return sorted(p.name for p in (self.install / "venvs").iterdir())


def _nothing_installed(r: Rig):
    assert not (r.install / "venv").exists()
    assert not (r.install / "venvs").exists() or r.envs() == []
    assert not r.calls.exists()


@pytest.mark.parametrize("env,reason", [
    ({"SCANIX500_MACHINE": "x86_64"}, "held: other-arch: scanix500 0.12.0 is built for arm64, this Mac is x86_64"),
    ({"FAKE_MISSING": "sane-backends"}, "held: needs-sane-backends: scanix500 needs sane-backends"),
    ({"FAKE_PY": "3.14"}, "held: other-python: scanix500 0.12.0 needs Python 3.13, Homebrew has 3.14"),
])
def test_held_changes_nothing(tmp_path, env, reason):
    r = Rig(tmp_path)
    result = r.run(**env)
    assert result.returncode == 3, result.stderr
    assert reason in result.stderr
    _nothing_installed(r)


def test_installs_offline_and_checks_the_new_app(tmp_path):
    r = Rig(tmp_path)
    result = r.run()
    assert result.returncode == 0, result.stderr
    assert (r.install / "VERSION").read_text() == "0.12.0 (v0.12.0)\n"
    assert os.readlink(r.install / "venv").startswith("venvs/0.12.0-")
    pip = (tmp_path / "pip-calls").read_text()
    assert "--no-index --find-links" in pip and "scanix500[menubar]==0.12.0 python-sane" in pip
    assert "bootstrap" in r.calls.read_text()
    assert os.readlink(tmp_path / "link" / "scanix500").endswith("install/venv/bin/scanix500")


def test_keeps_the_previous_environment_only(tmp_path):
    r = Rig(tmp_path)
    venvs = r.install / "venvs"
    for old in ("0.11.4-20261101T000000", "0.11.5-20261120T000000"):
        (venvs / old / "bin").mkdir(parents=True)
    os.symlink("venvs/0.11.5-20261120T000000", r.install / "venv")
    assert r.run().returncode == 0
    names = r.envs()
    assert "0.11.5-20261120T000000" in names and "0.11.4-20261101T000000" not in names
    assert len(names) == 2


def test_wrong_reported_version_fails_before_switching(tmp_path):
    r = Rig(tmp_path)
    result = r.run(FAKE_REPORTED="0.11.5")
    assert result.returncode == 1
    assert "failed: import: scanix500 --version printed 'scanix500 0.11.5', expected 'scanix500 0.12.0'" in result.stderr
    _nothing_installed(r)


def test_pip_failure_fails_before_switching(tmp_path):
    r = Rig(tmp_path)
    result = r.run(FAKE_PIP_STATUS="1")
    assert result.returncode == 1
    assert "failed: pip: pip could not install" in result.stderr
    _nothing_installed(r)


@pytest.mark.parametrize("field", ["scanning", "collecting"])
def test_busy_app_holds_the_update(tmp_path, field):
    r = Rig(tmp_path)
    r.busy(**{field: True})
    result = r.run()
    assert result.returncode == 3
    assert "held: busy: a scan or a button collection is under way" in result.stderr
    _nothing_installed(r)


def test_a_stale_busy_file_does_not_hold(tmp_path):
    r = Rig(tmp_path)
    r.idle.parent.mkdir(parents=True)
    old = _stamp(datetime.now(timezone.utc) - timedelta(minutes=5))
    r.idle.write_text(json.dumps({"at": old, "version": "0.11.5", "scanning": True, "collecting": False}))
    assert r.run().returncode == 0


def test_app_that_does_not_start_is_rolled_back(tmp_path):
    r = Rig(tmp_path)
    prev = r.install / "venvs" / "0.11.5-20261120T000000"
    (prev / "bin").mkdir(parents=True)
    os.symlink("venvs/0.11.5-20261120T000000", r.install / "venv")
    (r.install / "VERSION").write_text("0.11.5 (v0.11.5)\n")
    result = r.run(FAKE_START="fail")
    assert result.returncode == 1
    assert "failed: health-check: scanix500 0.12.0 didn't start within 2 s; put back 0.11.5 (v0.11.5)" in result.stderr
    assert os.readlink(r.install / "venv") == "venvs/0.11.5-20261120T000000"
    assert (r.install / "VERSION").read_text() == "0.11.5 (v0.11.5)\n"
    assert r.envs() == ["0.11.5-20261120T000000"]
    assert r.calls.read_text().count("bootstrap") == 2  # the new one, then the old one again


def test_first_install_that_does_not_start_says_so(tmp_path):
    r = Rig(tmp_path)
    result = r.run(FAKE_START="fail")
    assert result.returncode == 1
    assert "there was no earlier environment to put back" in result.stderr


def test_missing_release_file(tmp_path):
    r = Rig(tmp_path)
    (r.release / "RELEASE").unlink()
    result = r.run()
    assert result.returncode == 1 and "failed: invalid: no RELEASE file" in result.stderr
