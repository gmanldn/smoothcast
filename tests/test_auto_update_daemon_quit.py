"""Updater plumbing for the headless daemon (#2007): verified quit, probe entry, quiet restart."""
import signal
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
sys.path.insert(0, str(ROOT / "src"))
import auto_update as A  # noqa: E402
import daemon_default  # noqa: E402
import managed_probe  # noqa: E402

DAEMON_ARGV = ["/usr/bin/python3", "/opt/smoothcast/src/sc_core_daemon.py"]


# Linux-only path: off Linux the endpoint alone decides (by design); /proc is Linux-only.
LINUX_PROC = pytest.mark.skipif(not Path("/proc/self/cmdline").is_file(),
                                reason="Linux-only /proc update path")


def _endpoint(pid):
    return lambda: {"pid": pid, "url": "http://127.0.0.1:1/"}


def _no_gdbus(*_a, **_k):
    raise AssertionError("a daemon pid must never be addressed over D-Bus")


def test_verified_daemon_is_stopped_with_sigterm_not_dbus():
    sent = []
    assert A.request_primary_quit(
        4242, run=_no_gdbus, kill=lambda pid, sig: sent.append((pid, sig)),
        daemon_check=lambda pid: True)
    assert sent == [(4242, signal.SIGTERM)]


def test_kill_failure_is_reported_not_raised():
    def gone(_pid, _sig):
        raise ProcessLookupError

    assert A.request_primary_quit(1, run=_no_gdbus, kill=gone, daemon_check=lambda p: True) is False


def test_unverified_pid_falls_through_to_the_gui_path_and_is_never_signalled(monkeypatch):
    seen = []

    def run(cmd, **_kw):
        seen.append(cmd)
        raise OSError("no gdbus here")

    import types
    monkeypatch.setitem(sys.modules, "launch",
                        types.SimpleNamespace(app_identity=lambda: ("a", "/a")))
    assert A.request_primary_quit(
        7, run=run, kill=lambda *a: pytest.fail("must not signal an unverified pid"),
        daemon_check=lambda p: False) is False
    assert seen and seen[0][0] == "gdbus"


@pytest.mark.parametrize("endpoint,argv,ok", [
    (_endpoint(10), DAEMON_ARGV, True),
    (_endpoint(11), DAEMON_ARGV, False),                      # endpoint names another pid
    (lambda: None, DAEMON_ARGV, False),                       # no endpoint: not a live daemon
    (_endpoint(10), ["/usr/bin/python3", "/x/src/cast_control.py"], False),  # GTK pid
    (_endpoint(10), ["/usr/bin/sleep", "1000"], False),       # recycled pid
    (_endpoint(10), ["/usr/bin/python3", "-m", "http.server", "/x/sc_core_daemon.py"], False),
])
def test_daemon_pid_verification_needs_endpoint_and_command(endpoint, argv, ok):
    assert A._verified_daemon_pid(10, read_endpoint=endpoint, cmdline=lambda pid: argv) is ok


@LINUX_PROC
def test_real_process_table_never_verifies_an_unrelated_pid(tmp_path):
    import os
    assert A._verified_daemon_pid(os.getpid(), read_endpoint=_endpoint(os.getpid())) is False


def _generation(tmp_path, *names):
    gen = tmp_path / "gen"
    (gen / "src").mkdir(parents=True)
    for name in names:
        (gen / "src" / name).write_text("pass\n")
    return gen


@pytest.mark.parametrize("names,expected", [
    (("cast_control.py",), True),
    (("sc_core_daemon.py",), True),       # a generation that already dropped the GTK app
    (("cast_control.py", "sc_core_daemon.py"), True),
    ((), False),
])
def test_probe_entry_accepts_gtk_app_or_daemon(tmp_path, names, expected):
    assert managed_probe.entry_present(_generation(tmp_path, *names)) is expected


def test_health_probe_accepts_a_daemon_only_generation(tmp_path):
    gen = _generation(tmp_path, "sc_core_daemon.py")
    (gen / "setup").mkdir()
    (gen / "sc.py").write_text("pass\n")
    done = type("D", (), {"returncode": 0})()
    assert A.health_probe(gen, env_ok=lambda _p: True, run=lambda *a, **k: done)


@pytest.mark.parametrize("args,running,quiet", [
    (["--minimised"], False, True), (["--minimized"], True, True), ([], False, False)])
def test_quiet_restart_starts_or_attaches_without_a_browser(tmp_path, args, running, quiet):
    seen = {}

    def start(command, **kw):
        seen["start"] = kw["quiet"]
        return 0

    def attach(**kw):
        seen["attach"] = kw["quiet"]
        return 0

    assert daemon_default.run(args, python="/py", root=tmp_path, env={}, running=lambda: running,
                              start=start, attach=attach) == 0
    assert seen == ({"attach": quiet} if running else {"start": quiet})


@pytest.mark.parametrize("daemon,expected", [(True, False), (False, True)])
def test_a_live_daemon_cast_is_never_a_qualified_handoff(tmp_path, monkeypatch, daemon, expected):
    """The daemon stops a live cast on SIGTERM (#3284), so the updater must defer, not hand off."""
    import types
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "session.json").write_text("{}")
    launch = types.SimpleNamespace(
        gui_instances=lambda **kw: [7] if (daemon or not kw.get("daemon_only")) else [])
    monkeypatch.setitem(sys.modules, "launch", launch)
    monkeypatch.setitem(sys.modules, "paths", types.SimpleNamespace(cache_dir=lambda: cache))
    monkeypatch.setitem(sys.modules, "portal_uploads",
                        types.SimpleNamespace(default_upload_root=lambda: tmp_path))
    monkeypatch.setitem(sys.modules, "checkout_refresh",
                        types.SimpleNamespace(installed_revision=lambda root: None))
    monkeypatch.setitem(sys.modules, "version",
                        types.SimpleNamespace(live_revision=lambda *a: None))
    monkeypatch.setattr(A, "qualified_handoff", lambda installed: True)
    monkeypatch.setattr(A, "installation_primaries", lambda installed: [7])
    assert A.gather_facts(tmp_path)["handoff_ok"] is expected
