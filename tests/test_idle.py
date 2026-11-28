import json
import stat
from datetime import datetime, timezone

from scanix500.idle import IdleWriter, idle_record, write_idle


def test_record_is_utc_and_plain_booleans():
    at = datetime(2026, 11, 28, 21, 5, 7, tzinfo=timezone.utc)
    assert idle_record("0.12.0", 0, [], now=at) == {
        "at": "2026-11-28T21:05:07Z", "version": "0.12.0", "scanning": False, "collecting": False}


def test_write_replaces_the_file_readable_by_all(tmp_path):
    path = tmp_path / "state" / "idle.json"
    write_idle(path, {"version": "1"})
    write_idle(path, {"version": "2"})
    assert json.loads(path.read_text()) == {"version": "2"}
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert [p.name for p in path.parent.iterdir()] == ["idle.json"]  # no temporary file left


def test_writer_reports_the_probes(tmp_path):
    path = tmp_path / "idle.json"
    state = {"scanning": True, "collecting": False}
    w = IdleWriter(path, "0.12.0", lambda: state["scanning"], lambda: state["collecting"])
    w.write_once()
    assert json.loads(path.read_text())["scanning"] is True
    state.update(scanning=False, collecting=True)
    w.write_once()
    r = json.loads(path.read_text())
    assert (r["version"], r["scanning"], r["collecting"]) == ("0.12.0", False, True)


def test_a_failing_probe_never_raises_and_logs_once(tmp_path, caplog):
    def boom():
        raise RuntimeError("nope")
    w = IdleWriter(tmp_path / "idle.json", "1", boom, lambda: False)
    w.write_once(); w.write_once()
    assert not (tmp_path / "idle.json").exists()
    assert sum("Could not write" in r.message for r in caplog.records) == 1


def test_start_writes_at_once_and_stop_ends_it(tmp_path):
    w = IdleWriter(tmp_path / "idle.json", "1", lambda: False, lambda: False, interval=3600)
    w.start()
    assert (tmp_path / "idle.json").exists()
    w.stop()
