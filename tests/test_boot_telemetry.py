"""Service-runner boot telemetry (#3765): fakes only, injectable clocks, no gi, no network."""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import boot_telemetry as bt
import daemon_service
import install_store


def _store(tmp_path):
    path = tmp_path / "s.sqlite3"
    install_store.initialize(path, record_start=False)
    return path


def test_timer_marks_first_wins_in_ms():
    now = [10.0]
    timer = bt.BootTimer(lambda: now[0], origin=9.0)
    assert timer.mark("portal") == 1000
    now[0] = 12.0
    assert timer.mark("portal") == 1000 and timer.mark("receiver") == 3000


def test_exit_classes():
    assert bt.exit_class(0, requested=True) == "requested_stop"
    assert bt.exit_class(0) == "left_unasked" and bt.exit_class(75) == "left_unasked"
    assert bt.exit_class(3) == "other_owner" and bt.exit_class(9) == "failed"


def test_competing_counts_and_unknown():
    def find(**kw):
        return [1] if kw.get("daemon_only") else [1, 2, 3]
    assert bt.competing_counts(find) == {"daemons": 1, "windows": 2}

    def boom(**_):
        raise OSError
    assert bt.competing_counts(boom) == {}


def test_blocker_names_pid_and_opaque_profile(tmp_path):
    (tmp_path / "7").mkdir()
    (tmp_path / "7" / "environ").write_bytes(b"A=1\0XDG_CONFIG_HOME=/home/me/secret-dir\0")
    (tmp_path / "9").mkdir()
    (tmp_path / "9" / "environ").write_bytes(b"A=1\0")
    d = bt.blocker([9, 7], tmp_path)
    assert d["blocker_pid"] == 7 and d["blocker_profile"].startswith("p-")
    assert "secret" not in json.dumps(d)
    assert bt.blocker([9], tmp_path)["blocker_profile"] == "default"
    assert bt.blocker([9], tmp_path / "none")["blocker_profile"] == "unknown"
    assert bt.blocker_suffix(d) == f" (pid 7, profile {d['blocker_profile']})" and bt.blocker_suffix({}) == ""


def test_record_boot_exit_deferral_and_report(tmp_path):
    path = _store(tmp_path)
    (tmp_path / "uptime").write_text("1000.0 5.0\n")
    timer = bt.BootTimer(lambda: 5.0, origin=4.0)
    timer.mark("portal")
    details = bt.boot_details(timer, "none_configured", {"daemons": 0, "windows": 1}, 2)
    assert details == {"ready_ms": 1000, "receiver": "none_configured", "daemons": 0,
                       "windows": 1, "portal_ms": 1000, "restarts": 2}
    assert bt.record("daemon_boot", details, path=path)
    assert bt.note_exit(75, requested=False, shutdown_ms=40, path=path)
    assert bt.record("update_deferred", {"blocker_pid": 7, "blocker_profile": "default", "pin": "1234"}, path=path)
    assert not bt.record("other_event", {}, path=path)
    rep = bt.report(path=path, find=lambda **k: [], proc_root=tmp_path)
    assert rep["boot"]["portal_ms"] == 1000 and rep["exit"]["exit_class"] == "left_unasked"
    assert rep["exit"]["shutdown_ms"] == 40
    assert rep["update_deferred"] == {"age_s": rep["update_deferred"]["age_s"], "blocker_pid": 7,
                                      "blocker_profile": "default"}  # unknown key dropped
    assert rep["restarts_since_boot"] == 1 and rep["competing_now"] == {"daemons": 0, "windows": 0}
    assert bt.report(path=tmp_path / "missing", find=lambda **k: [])["store"] is False


def test_record_without_store_is_noop(tmp_path):
    assert bt.record("daemon_boot", {}, path=tmp_path / "none") is False


def test_supervise_records_exit_and_shutdown_time():
    class P:
        def wait(self, timeout=None):
            if not stopped:
                raise subprocess.TimeoutExpired("x", timeout)
            return 0
    stopped = []
    ticks = iter([0.0, 2.5])
    req = threading.Event()
    req.set()
    seen = []
    code = daemon_service.supervise(
        P(), req, clock=lambda: next(ticks), stop=lambda p: stopped.append(1),
        note_exit=lambda c, **kw: seen.append((c, kw)) or True)
    assert code == 0 and seen == [(0, {"requested": True, "shutdown_ms": 2500})]


def test_supervise_unasked_exit_is_class_left_unasked():
    class P:
        def wait(self, timeout=None):
            return 0
    seen = []
    with open(os.devnull, "w") as err:
        code = daemon_service.supervise(P(), threading.Event(), err=err,
                                        note_exit=lambda c, **kw: seen.append((c, kw)) or True)
    assert code == 75 and seen == [(0, {"requested": False, "shutdown_ms": None})]


def test_boot_report_script_runs_offline():
    root = Path(__file__).resolve().parents[1]
    out = subprocess.run([sys.executable, "-I", str(root / "scripts" / "boot_report.py")],
                         capture_output=True, text=True, timeout=60,
                         env={"HOME": str(root / ".nonexistent"), "PATH": "/usr/bin"})
    assert out.returncode == 0, out.stderr
    assert "competing_now" in json.loads(out.stdout)
