"""Daemon launch plumbing (#2007): endpoint file, portal parameters, receipts, start/attach."""
from __future__ import annotations

import io
import os
import sys
from pathlib import Path

import pytest

import core_process
import daemon_launch as dl


@pytest.fixture
def endpoint(short_ipc_path, monkeypatch):
    runtime_var = "LOCALAPPDATA" if os.name == "nt" else "XDG_RUNTIME_DIR"
    monkeypatch.setenv(runtime_var, str(short_ipc_path))
    path = dl.endpoint_path()
    assert path.is_relative_to(short_ipc_path)
    return path


def test_endpoint_round_trip_and_private(endpoint):
    dl.write_endpoint("http://192.168.1.5:50123/", "123456", path=endpoint)
    if os.name != "nt":  # Windows has no POSIX mode bits; the per-user profile ACL is the boundary
        assert endpoint.stat().st_mode & 0o077 == 0
    assert dl.read_endpoint(endpoint) == {"pid": os.getpid(), "url": "http://192.168.1.5:50123/",
                                          "pin": "123456"}


@pytest.mark.parametrize("payload", [
    b"", b"[]", b"not json", b'{"pid": true, "url": "http://x/"}',
    b'{"pid": 1, "url": "javascript:alert(1)"}', b'{"pid": 4242424, "url": "http://1.2.3.4:5/"}',
    b'{"pid": %d, "url": "http://1.2.3.4:5/", "pin": "abc"}',
    b'{"pid": %d, "url": "http://1.2.3.4:5/", "pin": 12}',
])
def test_malformed_or_stale_endpoint_is_none(endpoint, payload):
    endpoint.parent.mkdir(parents=True, exist_ok=True)
    endpoint.write_bytes(payload % os.getpid() if b"%d" in payload else payload)
    assert dl.read_endpoint(endpoint) is None


def test_oversized_endpoint_is_none(endpoint):
    endpoint.parent.mkdir(parents=True, exist_ok=True)
    endpoint.write_bytes(b" " * 5000)
    assert dl.read_endpoint(endpoint) is None


def test_clear_endpoint_only_removes_own(endpoint):
    dl.write_endpoint("http://127.0.0.1:1/", None, path=endpoint, pid=os.getpid() + 1)
    dl.clear_endpoint(endpoint)
    assert endpoint.exists()
    dl.clear_endpoint(endpoint, pid=os.getpid() + 1)
    assert not endpoint.exists()


def test_portal_environment_follows_the_profile():
    env = dl.portal_environment({"portal_port": 51000, "portal_port_custom": True, "house_pin_enabled": True}, {},
                                pick_ip=lambda: "192.168.1.9")
    assert env == {"SMOOTHCAST_PORTAL_BIND": "192.168.1.9", "SMOOTHCAST_PORTAL_PORT": "51000",
                   "SMOOTHCAST_PORTAL_PIN_REQUIRED": "1"}


def test_portal_environment_defaults_and_overrides():
    env = dl.portal_environment({}, {"SMOOTHCAST_PORTAL_PORT": "5"}, pick_ip=lambda: None)
    assert env == {"SMOOTHCAST_PORTAL_BIND": "127.0.0.1", "SMOOTHCAST_PORTAL_PORT": "5",
                   "SMOOTHCAST_PORTAL_PIN_REQUIRED": "0"}


def _forbidden_lan():
    raise AssertionError("LAN address must not even be probed in a test context")


def test_portal_environment_never_binds_the_lan_in_a_test_context():
    """#3729: a test-context daemon that leaked would be an open LAN portal.

    The guard was authored (c523a7620) and reverted (3af125e61) on its own branch,
    so it never reached develop while #3729's daemon-reaping work did. A raising
    ``pick_ip`` proves the address is never even discovered, not merely ignored.
    """
    env = dl.portal_environment({}, {"SMOOTHCAST_TEST_CONTEXT": "1"}, pick_ip=_forbidden_lan)
    assert env["SMOOTHCAST_PORTAL_BIND"] == "127.0.0.1"
    # An explicitly supplied address still wins, but is never discovered here.
    env = dl.portal_environment(
        {}, {"SMOOTHCAST_TEST_CONTEXT": "1", "SMOOTHCAST_PORTAL_BIND": "127.0.0.2"},
        pick_ip=_forbidden_lan)
    assert env["SMOOTHCAST_PORTAL_BIND"] == "127.0.0.2"
    # Outside the test context the private LAN address is still the chosen bind.
    assert dl.portal_environment({}, {}, pick_ip=lambda: "192.168.1.9")[
        "SMOOTHCAST_PORTAL_BIND"] == "192.168.1.9"


def test_launch_environment_keeps_a_test_context_daemon_on_loopback():
    """The guarantee holds through the real launcher, not only the helper."""
    env = dl.launch_environment({"SMOOTHCAST_TEST_CONTEXT": "1"}, cfg={}, pick_ip=_forbidden_lan)
    assert env["SMOOTHCAST_PORTAL_BIND"] == "127.0.0.1"


def test_build_identity_writes_activation_receipt(tmp_path, monkeypatch):
    ready = tmp_path / "ready"
    sha = "a" * 40
    monkeypatch.setattr(dl.version, "RUNNING_REVISION", sha)
    monkeypatch.setattr(dl.version, "publish_live_revision", lambda *a, **k: True)
    monkeypatch.setitem(sys.modules, "install_store", type(sys)("install_store"))
    dl.publish_build_identity({"SMOOTHCAST_ACTIVATION_READY": str(ready)})
    assert ready.read_bytes() == sha.encode()


def test_build_identity_without_receipt_path_is_quiet(monkeypatch):
    monkeypatch.setattr(dl.version, "RUNNING_REVISION", None)
    dl.publish_build_identity({})


class FakeProc:
    def __init__(self, pid=os.getpid(), code=None):
        self.pid, self.code, self.terminated = pid, code, False

    def poll(self):
        return self.code

    def terminate(self):
        self.terminated = True
        self.code = -15

    def wait(self, _t=None):
        return self.code

    def kill(self):
        self.code = -9


def _start(proc, endpoint, log, *, publish=None, timeout=0.3, quiet=False):
    out, opened = io.StringIO(), []
    if publish:
        dl.write_endpoint(*publish, path=endpoint)
    code = dl.start(["x"], cwd=Path("."), env={}, out=out, opener=lambda u: opened.append(u) or True,
                    timeout=timeout, popen=lambda *a, **k: (proc, log), quiet=quiet)
    return code, out.getvalue(), opened


def test_start_opens_browser_at_published_url(endpoint, tmp_path):
    code, out, opened = _start(FakeProc(), endpoint, tmp_path / "l",
                               publish=("http://127.0.0.1:50000/", "246810"))
    assert code == 0 and opened == ["http://127.0.0.1:50000/"]
    assert "http://127.0.0.1:50000/" in out and "246810" in out


def test_start_quiet_prints_but_never_opens(endpoint, tmp_path):
    code, out, opened = _start(FakeProc(), endpoint, tmp_path / "l", quiet=True,
                               publish=("http://127.0.0.1:50000/", "246810"))
    assert code == 0 and opened == [] and "50000" in out
    assert "246810" not in out


def test_start_reports_early_exit_with_log_path(endpoint, tmp_path):
    log = tmp_path / "core.log"
    code, out, opened = _start(FakeProc(code=1), endpoint, log)
    assert code == 1 and opened == [] and str(log) in out and "status 1" in out


def test_start_terminates_a_daemon_that_never_serves(endpoint, tmp_path):
    proc = FakeProc()
    code, out, _ = _start(proc, endpoint, tmp_path / "log", timeout=0.2)
    assert code != 0 and proc.terminated and "did not start serving" in out


def test_start_oserror_is_a_clear_failure(endpoint, tmp_path):
    out = io.StringIO()

    def boom(*a, **k):
        raise OSError("no exec")
    assert dl.start(["x"], cwd=Path("."), env={}, out=out, popen=boom) == 1
    assert "no exec" in out.getvalue()


def test_lost_start_race_attaches_to_the_winner(endpoint, tmp_path, monkeypatch):
    dl.write_endpoint("http://127.0.0.1:50001/", None, path=endpoint)
    out, opened = io.StringIO(), []
    monkeypatch.setattr(dl.core_process, "is_core_process", lambda pid: pid == os.getpid())
    code = dl.start(["x"], cwd=Path("."), env={}, out=out, timeout=0.3,
                    opener=lambda u: opened.append(u) or True,
                    popen=lambda *a, **k: (FakeProc(pid=os.getpid() + 7, code=dl.ALREADY_RUNNING),
                                           tmp_path / "l"))
    assert code == 0 and opened == ["http://127.0.0.1:50001/"]


def test_attach_without_endpoint_is_an_error(endpoint):
    out = io.StringIO()
    assert dl.attach(out=out, timeout=0.2) == dl.ALREADY_RUNNING
    assert "already running" in out.getvalue()


def test_attach_waits_through_shared_readiness_window(monkeypatch):
    elapsed = [0.0]
    announced = {"pid": os.getpid(), "url": "http://127.0.0.1:50005/"}
    original_wait = dl.wait_endpoint
    seen = {}

    monkeypatch.setattr(dl, "read_endpoint",
                        lambda: announced if elapsed[0] >= 22.0 else None)
    monkeypatch.setattr(dl, "core_running", lambda: True)

    def advance(seconds):
        elapsed[0] += seconds

    def wait(**kwargs):
        seen["timeout"] = kwargs["timeout"]
        return original_wait(**kwargs, sleep=advance, clock=lambda: elapsed[0])

    monkeypatch.setattr(dl, "wait_endpoint", wait)
    out = io.StringIO()
    code = dl.attach(quiet=True, out=out, verify=lambda pid: pid == os.getpid())

    assert code == 0
    assert seen["timeout"] == dl.READY_TIMEOUT_S
    assert elapsed[0] >= 22.0
    assert "http://127.0.0.1:50005/" in out.getvalue()


def test_attach_stops_waiting_when_core_ownership_disappears(monkeypatch):
    elapsed = [0.0]
    ownership = iter((True, False))
    original_wait = dl.wait_endpoint
    monkeypatch.setattr(dl, "read_endpoint", lambda: None)
    monkeypatch.setattr(dl, "core_running", lambda: next(ownership))

    def advance(seconds):
        elapsed[0] += seconds

    def wait(**kwargs):
        return original_wait(**kwargs, sleep=advance, clock=lambda: elapsed[0])

    monkeypatch.setattr(dl, "wait_endpoint", wait)
    assert dl.attach(quiet=True, out=io.StringIO()) == dl.ALREADY_RUNNING
    assert elapsed[0] == 0.1


def test_attach_timeout_message_does_not_recommend_stopping_service(monkeypatch, tmp_path):
    monkeypatch.setattr(dl, "wait_endpoint", lambda **kwargs: None)
    log = tmp_path / "core.log"
    monkeypatch.setattr(dl, "log_path", lambda: log)
    out = io.StringIO()

    assert dl.attach(quiet=True, out=out) == dl.ALREADY_RUNNING
    assert str(log) in out.getvalue()
    assert "retry once it is ready" in out.getvalue()
    assert "stop that process" not in out.getvalue()


def test_no_browser_env_suppresses_open(endpoint, monkeypatch):
    monkeypatch.setenv(dl.BROWSER_FREE_ENV, "1")
    opened = []
    dl.announce({"url": "http://127.0.0.1:1/"}, out=io.StringIO(), opener=opened.append)
    assert opened == []


def test_start_passes_the_profile_portal_bind_so_the_daemon_serves(endpoint, monkeypatch, tmp_path):
    # #3334 (Refs #3274): without SMOOTHCAST_PORTAL_BIND the daemon hosts no portal,
    # publishes no endpoint and start() terminates it after READY_TIMEOUT_S. The real
    # daemon_default.run -> start path must hand the profile's bind/port/PIN over.
    import functools

    import config_persistence
    import headless_portal
    import lan_interfaces

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
    import daemon_default

    monkeypatch.setattr(config_persistence, "load_config",
                        lambda *a, **k: {"portal_port": 8765, "house_pin_enabled": False})
    monkeypatch.setattr(lan_interfaces, "select_private_lan_ip", lambda: "192.168.1.20")
    seen = {}

    def popen(command, *, cwd, env):
        seen["env"] = env
        return FakeProc(pid=os.getpid() + 9, code=1), tmp_path / "core.log"

    start = functools.partial(dl.start, out=io.StringIO(), timeout=0, popen=popen)
    daemon_default.run([], python="/py", root=tmp_path, env={"A": "1"},
                       running=lambda: False, start=start, attach=lambda **k: 99)
    env = seen["env"]
    assert env["A"] == "1"
    assert headless_portal.bind_address(env) == ("192.168.1.20", 666)
    assert env["SMOOTHCAST_PORTAL_PIN_REQUIRED"] == "0"


def test_start_keeps_portal_values_the_caller_already_set(endpoint, monkeypatch, tmp_path):
    import config_persistence
    import lan_interfaces

    monkeypatch.setattr(config_persistence, "load_config", lambda *a, **k: {})
    monkeypatch.setattr(lan_interfaces, "select_private_lan_ip", lambda: "192.168.1.20")
    seen = {}

    def popen(command, *, cwd, env):
        seen["env"] = env
        return FakeProc(pid=os.getpid() + 9, code=1), tmp_path / "core.log"

    dl.start(["x"], cwd=tmp_path, out=io.StringIO(), timeout=0, popen=popen,
             env={"SMOOTHCAST_PORTAL_BIND": "127.0.0.1", "SMOOTHCAST_PORTAL_PORT": "0"})
    assert seen["env"]["SMOOTHCAST_PORTAL_BIND"] == "127.0.0.1"
    assert seen["env"]["SMOOTHCAST_PORTAL_PORT"] == "0"



def test_automatic_port_migrates_legacy_value_and_respects_harness_override():
    for old in (0, 8009, 58959):
        cfg = {"portal_port": old}
        assert dl.portal_environment(cfg, {}, pick_ip=lambda: "192.168.0.200")[
            "SMOOTHCAST_PORTAL_PORT"] == "666"
        assert dl.portal_environment(cfg, {"SMOOTHCAST_PORTAL_PORT": "0"},
                                     pick_ip=lambda: "192.168.0.200")[
            "SMOOTHCAST_PORTAL_PORT"] == "0"


def test_endpoint_carries_daemon_build_identity(endpoint):
    dl.write_endpoint("http://192.168.1.5:8080/", None, path=endpoint, build="2.7.0-abcdef123456")
    assert dl.read_endpoint(endpoint)["build"] == "2.7.0-abcdef123456"


@pytest.mark.parametrize("verified", [True, False])
def test_interactive_launch_prefers_only_verified_portless_url(monkeypatch, verified):
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    monkeypatch.delenv(dl.BROWSER_FREE_ENV, raising=False)
    direct = "http://192.168.1.5:8080/"
    calls, opened = [], []
    out = io.StringIO()

    def verify(url, build):
        calls.append((url, build))
        return ("http://smoothcast.local/", "") if verified else (None, "TCP port 80 refused")

    monkeypatch.setattr(dl, "verified_entry_url", verify)
    dl.announce({"url": direct, "build": "2.7.0-abcdef123456"}, out=out, opener=opened.append)
    assert calls == [(direct, "2.7.0-abcdef123456")]
    assert opened == ["http://smoothcast.local/" if verified else direct]
    assert direct in out.getvalue()
    assert verified or "TCP port 80 refused" in out.getvalue()
    assert "SmoothCast node access: " + direct in out.getvalue()
    assert ("VERIFIED on this machine" if verified else "NOT VERIFIED") in out.getvalue()


def test_quiet_and_test_launch_never_probe_lan(monkeypatch):
    monkeypatch.setattr(dl, "verified_entry_url", lambda *a: pytest.fail("unexpected LAN probe"))
    endpoint = {"url": "http://192.168.1.5:8080/", "build": "2.7.0-abcdef123456"}
    dl.announce(endpoint, out=io.StringIO(), open_browser=False)
    monkeypatch.setenv("SMOOTHCAST_TEST_CONTEXT", "1")
    dl.announce(endpoint, out=io.StringIO(), opener=lambda u: True)


def test_verifier_timeout_and_non_lan_targets_fail_closed(monkeypatch):
    import subprocess
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        assert kwargs["timeout"] == 8
        raise subprocess.TimeoutExpired(command, 8)

    monkeypatch.setattr(dl.subprocess, "run", run)
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert dl.verified_entry_url("http://127.0.0.1:8080/", "build")[0] is None
    assert calls == []
    assert dl.verified_entry_url("http://192.168.1.5:8080/", "build")[0] is None
    assert len(calls) == 1


# ---- #5567: an endpoint is announced only for a verified SmoothCast daemon -------------------

def test_attach_never_announces_an_endpoint_naming_an_unrelated_live_pid(endpoint):
    """A killed daemon's leftover endpoint (recycled pid) must not be shown as the web UI."""
    dl.write_endpoint("http://127.0.0.1:50002/", None, path=endpoint)   # pid == this pytest process
    out, opened = io.StringIO(), []
    code = dl.attach(out=out, timeout=0.2, opener=lambda u: opened.append(u) or True)
    assert code == dl.ALREADY_RUNNING and opened == []
    assert "50002" not in out.getvalue()


def test_attach_still_follows_a_verified_daemon(endpoint, monkeypatch):
    monkeypatch.delenv(dl.BROWSER_FREE_ENV, raising=False)  # a runner may export it
    dl.write_endpoint("http://127.0.0.1:50003/", None, path=endpoint)
    out, opened = io.StringIO(), []
    assert dl.attach(out=out, timeout=0.2, opener=lambda u: opened.append(u) or True,
                     verify=lambda pid: pid == os.getpid()) == 0
    assert opened == ["http://127.0.0.1:50003/"]


def test_held_core_lock_with_previous_daemons_stale_endpoint_prints_no_old_url(endpoint):
    """The core lock is held by a new daemon that has not published yet; the old URL stays unseen."""
    dl.write_endpoint("http://127.0.0.1:50004/", None, path=endpoint)
    out = io.StringIO()
    code = dl.main([], running=lambda: True, attach_daemon=lambda **k: dl.attach(out=out, timeout=0.2, **k),
                   queue=lambda m: None)
    assert code == dl.ALREADY_RUNNING and "50004" not in out.getvalue()


@pytest.mark.skipif(not Path("/proc/self/cmdline").is_file(), reason="Linux /proc check")
def test_is_core_process_checks_the_command_line(tmp_path):
    assert core_process.is_core_process(1, cmdline=lambda p: ["py", "/x/src/sc_core_daemon.py"])
    assert core_process.is_core_process(1, cmdline=lambda p: ["/usr/bin/smoothcast", "--core"])
    assert not core_process.is_core_process(1, cmdline=lambda p: ["python3", "-m", "pytest"])
    assert not core_process.is_core_process(os.getpid())          # a live, same-user, non-daemon process


def _no_proc(tmp_path):
    return tmp_path / "no-proc"          # simulates macOS / Windows: no /proc tree


def test_without_proc_a_recycled_pid_running_something_else_is_not_the_daemon(tmp_path):
    def other(pid):
        return True, ["/usr/bin/python3", "-m", "pytest"]
    assert core_process.is_core_process(4242, proc_root=_no_proc(tmp_path), process_info=other) is False


def test_without_proc_the_users_own_daemon_is_recognised(tmp_path):
    root = _no_proc(tmp_path)
    def daemon(pid):
        return True, ["python3", "/app/src/sc_core_daemon.py"]

    def frozen(pid):
        return True, ["C:\\SmoothCast\\SmoothCast.exe", "--core"]
    assert core_process.is_core_process(4242, proc_root=root, process_info=daemon) is True
    assert core_process.is_core_process(4242, proc_root=root, process_info=frozen) is True


def test_without_proc_another_users_daemon_or_a_gone_or_unreadable_pid_fails_closed(tmp_path):
    root = _no_proc(tmp_path)
    assert core_process.is_core_process(4242, proc_root=root,
                                        process_info=lambda pid: (False, ["py", "sc_core_daemon.py"])) is False
    assert core_process.is_core_process(4242, proc_root=root, process_info=lambda pid: None) is False

    def denied(pid):
        raise PermissionError("access denied")
    assert core_process.is_core_process(4242, proc_root=root, process_info=denied) is False


def test_the_default_provider_reads_this_process_through_psutil(tmp_path):
    info = core_process.psutil_process_info(os.getpid())
    assert info is not None and info[0] is True and info[1]          # our own pid, our own argv
    assert core_process.is_core_process(os.getpid(), proc_root=_no_proc(tmp_path)) is False   # pytest, not a daemon


def test_is_core_process_for_a_gone_pid_with_proc_present(tmp_path):
    (tmp_path / "proc").mkdir()
    assert core_process.is_core_process(4242, proc_root=tmp_path / "proc") is False


def test_owner_launch_prefers_published_loopback_to_lan_alias(endpoint, monkeypatch):
    direct = "http://192.168.1.5:8080/"
    local = "http://127.0.0.1:8080/"
    dl.write_endpoint(direct, None, path=endpoint, owner_url=local)
    record = dl.read_endpoint(endpoint)
    assert record["owner_url"] == local
    monkeypatch.delenv(dl.BROWSER_FREE_ENV, raising=False)
    monkeypatch.setattr(dl, "verified_entry_url", lambda *a: pytest.fail("owner launch must not resolve LAN alias"))
    opened = []
    dl.announce(record, out=io.StringIO(), opener=opened.append)
    assert opened == [local]


@pytest.mark.parametrize("bad", ["http://evil.invalid:8080/", "http://127.0.0.1:8081/",
                                  "http://127.0.0.1:8080/path", "http://127.0.0.1:8080/#x"])
def test_owner_endpoint_rejects_unrelated_destination(endpoint, bad):
    with pytest.raises(ValueError):
        dl.write_endpoint("http://192.168.1.5:8080/", None, path=endpoint, owner_url=bad)
