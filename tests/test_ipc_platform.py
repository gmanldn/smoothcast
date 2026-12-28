"""Windows branches of the daemon's IPC, singleton lock and path rules, driven on any host (#2007).

Nothing here proves behaviour on a real Windows machine (UNVERIFIED there): ``is_windows`` is
patched, ``os.getuid`` is removed, ``msvcrt`` and ``kernel32`` are faked, and the loopback TCP
transport is real.
"""
import errno
import json
import os
import socket
import sys
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

import daemon_launch
import ipc_platform
import local_api_transport as transport
import owner_arbitration
import paths
import sc_core_daemon


@pytest.fixture
def windows(monkeypatch, tmp_path):
    """Pretend to be Windows: no getuid, no fcntl, a fake msvcrt, LOCALAPPDATA under tmp_path."""
    monkeypatch.setattr(ipc_platform, "is_windows", lambda: True)
    monkeypatch.delattr(os, "getuid", raising=False)
    monkeypatch.setattr(ipc_platform, "fcntl", None)
    monkeypatch.setattr(ipc_platform, "msvcrt", FakeMsvcrt())
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    return tmp_path


class FakeMsvcrt:
    """Byte-range lock: a second handle on the same file cannot lock while the first is open."""
    LK_NBLCK, LK_UNLCK = 2, 0

    def __init__(self):
        self.held = {}  # inode -> fd

    def _alive(self, fd):
        try:
            os.fstat(fd)
            return True
        except OSError:
            return False

    def locking(self, fd, mode, nbytes):
        inode = os.fstat(fd).st_ino
        owner = self.held.get(inode)
        if mode == self.LK_UNLCK:
            if owner == fd:
                del self.held[inode]
            return
        if owner is not None and owner != fd and self._alive(owner):
            raise PermissionError(errno.EACCES, "locked")
        self.held[inode] = fd


def test_user_identity_and_paths_need_no_getuid(windows):
    assert not hasattr(os, "getuid")
    assert isinstance(ipc_platform.current_user(), (int, str))
    path = ipc_platform.default_endpoint_path()
    assert path == windows / "Local" / paths.APP_DIR / "runtime" / "core.sock"
    assert owner_arbitration.socket_path() == path
    assert sc_core_daemon.socket_path() == path


def test_posix_default_path_is_unchanged(monkeypatch):
    from pathlib import PurePosixPath
    monkeypatch.setattr(ipc_platform, "is_windows", lambda: False)
    # The pure path constructor models the selected POSIX branch even when
    # Python itself is running on a Windows qualification host.
    monkeypatch.setattr(ipc_platform, "Path", PurePosixPath)
    got = ipc_platform.default_endpoint_path({"XDG_RUNTIME_DIR": "/run/user/7"})
    assert got.as_posix() == "/run/user/7/smoothcast/core.sock"
    long = ipc_platform.default_endpoint_path({"XDG_RUNTIME_DIR": "/x" * 80})
    assert long.as_posix().startswith("/tmp/smoothcast-")


def test_singleton_lock_refuses_a_second_holder_and_frees_on_release(windows):
    lock = windows / "core.sock.lock"
    fd = ipc_platform.acquire_lock(lock)
    with pytest.raises(ipc_platform.AlreadyRunning):
        ipc_platform.acquire_lock(lock)
    assert owner_arbitration.core_owns(lock.with_name("core.sock")) is True
    ipc_platform.release_lock(fd)
    again = ipc_platform.acquire_lock(lock)  # a dead holder never blocks the next start
    ipc_platform.release_lock(again)


def test_unexpected_lock_failure_is_not_reported_as_already_running(windows, monkeypatch):
    def boom(fd, mode, n):
        raise OSError(errno.EIO, "disk")
    monkeypatch.setattr(ipc_platform.msvcrt, "locking", boom)
    with pytest.raises(OSError) as info:
        ipc_platform.acquire_lock(windows / "x.lock")
    assert not isinstance(info.value, ipc_platform.AlreadyRunning)


def test_directory_check_refuses_a_symlinked_endpoint_dir_on_windows(windows):
    real = windows / "real"
    real.mkdir()
    link = windows / "link"
    link.symlink_to(real)
    with pytest.raises(PermissionError):
        ipc_platform.check_private_dir(link, "me")
    ipc_platform.check_private_dir(real, "me")  # st_uid/mode bits are not meaningful there


def test_posix_directory_check_still_enforces_owner_and_mode(monkeypatch, tmp_path):
    monkeypatch.setattr(ipc_platform, "is_windows", lambda: False)
    d = tmp_path / "d"
    d.mkdir(mode=0o700)
    if os.name == "nt":
        # Windows cannot express a POSIX uid or mode via chmod. Drive the
        # actual POSIX validation algorithm with explicit metadata instead.
        owner, mode = 1000, [0o700]
        original = Path.stat

        def metadata(path, *args, **kwargs):
            if path == d:
                return SimpleNamespace(st_uid=owner, st_mode=stat.S_IFDIR | mode[0])
            if path == d.parent:
                return SimpleNamespace(st_uid=0, st_mode=stat.S_IFDIR | 0o755)
            return original(path, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(type(d), "stat", metadata)
            ipc_platform.check_private_dir(d, owner)
            with pytest.raises(PermissionError):
                ipc_platform.check_private_dir(d, owner + 1)
            mode[0] = 0o750
            with pytest.raises(PermissionError):
                ipc_platform.check_private_dir(d, owner)
    else:
        owner = os.getuid()
        ipc_platform.check_private_dir(d, owner)
        with pytest.raises(PermissionError):
            ipc_platform.check_private_dir(d, owner + 1)
        d.chmod(0o750)
        with pytest.raises(PermissionError):
            ipc_platform.check_private_dir(d, owner)


@pytest.fixture
def tcp_server(windows):
    srv = transport.LocalApiServer(windows / "Local" / paths.APP_DIR / "runtime" / "core.sock",
                                   lambda c, a: {"echo": c, **a}).start()
    yield srv
    srv.close()


def test_loopback_transport_round_trip_with_private_token_file(tcp_server):
    srv = tcp_server
    data = json.loads(srv.path.read_bytes())
    assert set(data) == {"port", "token", "pid"} and len(data["token"]) == 64
    if os.name != "nt":
        assert stat.S_IMODE(srv.path.stat().st_mode) == 0o600
    else:
        # Native Windows privacy is the per-profile ACL, not chmod bits.
        assert srv.path.is_relative_to(paths.runtime_dir())
        assert not srv.path.is_symlink()
        ipc_platform.check_private_dir(srv.path.parent, ipc_platform.current_user())
    assert srv._sock.getsockname()[0] == "127.0.0.1"  # never a LAN interface
    reply = transport.request(srv.path, "play", {"media": "a.mp4"}, request_id=3)
    assert reply == {"v": 1, "id": 3, "ok": True, "result": {"echo": "play", "media": "a.mp4"}}


def _raw(srv, first_line, second=None):
    port = json.loads(srv.path.read_bytes())["port"]
    with socket.create_connection(("127.0.0.1", port), timeout=2) as sock:
        sock.sendall(first_line)
        if second is not None:
            sock.sendall(second)
        sock.shutdown(socket.SHUT_WR)
        return sock.recv(4096)


def test_connection_without_or_with_wrong_token_is_dropped_silently(tcp_server):
    request = json.dumps({"v": 1, "id": 1, "cmd": "status", "args": {}}).encode() + b"\n"
    assert _raw(tcp_server, request) == b""  # a plain request line is not a token
    assert _raw(tcp_server, b"0" * 64 + b"\n", request) == b""
    assert _raw(tcp_server, b"\n", request) == b""
    token = json.loads(tcp_server.path.read_bytes())["token"].encode()
    assert b'"ok":true' in _raw(tcp_server, token + b"\n", request)  # and the right one still works


def test_second_daemon_is_refused_and_live_endpoint_survives(windows, tcp_server):
    before = tcp_server.path.read_bytes()
    other = transport.LocalApiServer(tcp_server.path, lambda c, a: None)
    with pytest.raises(transport.AlreadyRunning):
        other.start()
    assert tcp_server.path.read_bytes() == before
    assert transport.request(tcp_server.path, "status")["ok"] is True


def test_stale_endpoint_is_replaced_and_removed_on_close(windows):
    path = windows / "Local" / paths.APP_DIR / "runtime" / "core.sock"
    path.parent.mkdir(parents=True)
    path.write_text('{"port": 1, "token": "stale", "pid": 1}')
    srv = transport.LocalApiServer(path, lambda c, a: {}).start()
    assert json.loads(path.read_bytes())["token"] != "stale"
    srv.close()
    assert not path.exists()
    again = transport.LocalApiServer(path, lambda c, a: {}).start()  # lock was released
    again.close()


@pytest.mark.parametrize("content", [b"", b"[]", b'{"port": "x", "token": "t"}', b'{"port": 5}', b"\xff"])
def test_client_rejects_a_missing_or_malformed_endpoint(windows, content):
    path = windows / "ep"
    with pytest.raises(ConnectionError):
        transport.request(path, "status")
    path.write_bytes(content)
    with pytest.raises(ConnectionError):
        transport.request(path, "status")


class FakeKernel32:
    def __init__(self, exit_code=None):
        self.exit_code, self.closed = exit_code, []

    def OpenProcess(self, access, inherit, pid):
        return 7 if self.exit_code is not None else 0

    def GetExitCodeProcess(self, handle, ref):
        ref._obj.value = self.exit_code
        return 1

    def CloseHandle(self, handle):
        self.closed.append(handle)


def test_pid_liveness_on_windows_never_signals_the_process(windows, monkeypatch):
    def forbidden(*a):
        raise AssertionError("os.kill terminates a process on Windows")
    monkeypatch.setattr(os, "kill", forbidden)
    monkeypatch.setattr(ipc_platform, "_kernel32", lambda: FakeKernel32(259))
    assert ipc_platform.pid_alive(4242) is True
    monkeypatch.setattr(ipc_platform, "_kernel32", lambda: FakeKernel32(0))
    assert ipc_platform.pid_alive(4242) is False
    gone = FakeKernel32()
    monkeypatch.setattr(ipc_platform, "_kernel32", lambda: gone)
    monkeypatch.setattr(ipc_platform, "_last_error", lambda: 87)  # ERROR_INVALID_PARAMETER
    assert ipc_platform.pid_alive(4242) is False
    monkeypatch.setattr(ipc_platform, "_last_error", lambda: 5)  # ERROR_ACCESS_DENIED: exists
    assert ipc_platform.pid_alive(4242) is True


def test_published_endpoint_liveness_goes_through_the_platform_check(windows, monkeypatch, tmp_path):
    monkeypatch.setattr(ipc_platform, "pid_alive", lambda pid: pid == 99)
    target = tmp_path / "core.json"
    daemon_launch.write_endpoint("http://127.0.0.1:8123/", None, path=target, pid=99)
    assert daemon_launch.read_endpoint(target)["pid"] == 99
    daemon_launch.write_endpoint("http://127.0.0.1:8123/", None, path=target, pid=100)
    assert daemon_launch.read_endpoint(target) is None


def test_posix_pid_check_is_unchanged(monkeypatch):
    monkeypatch.setattr(ipc_platform, "is_windows", lambda: False)
    if os.name == "nt":
        # Never call the POSIX signal probe on a real Windows process.
        seen = []
        monkeypatch.setattr(os, "kill", lambda pid, sig: seen.append((pid, sig)))
        assert ipc_platform.pid_alive(os.getpid()) is True
        assert seen == [(os.getpid(), 0)]
    else:
        assert ipc_platform.pid_alive(os.getpid()) is True
    monkeypatch.setattr(os, "kill", lambda *a: (_ for _ in ()).throw(ProcessLookupError()))
    assert ipc_platform.pid_alive(1) is False


def test_daemon_main_registers_only_signals_this_platform_has(monkeypatch):
    seen, ignored = [], []
    ignore = sc_core_daemon.signal.SIG_IGN
    monkeypatch.setattr(sc_core_daemon.signal, "signal",
                        lambda n, h: (ignored if h is ignore else seen).append(n))
    monkeypatch.setattr(sc_core_daemon, "run", lambda stop=None: 0)
    assert sc_core_daemon.main() == 0
    assert sc_core_daemon.signal.SIGTERM in seen and sc_core_daemon.signal.SIGINT in seen
    if not hasattr(sc_core_daemon.signal, "SIGBREAK"):
        assert len(seen) == 2
    assert ignored == seen  # every handled stop signal is ignored once run() returns (#3292)
    monkeypatch.setattr(sc_core_daemon.signal, "SIGBREAK", 21, raising=False)
    seen.clear()
    ignored.clear()
    sc_core_daemon.main()
    assert 21 in seen
    assert ignored == seen


_DAEMON_SCRIPT = r'''
import builtins, errno, os, sys, threading
for name in ("fcntl", "pwd", "grp", "termios", "resource"):
    sys.modules[name] = None  # import raises ImportError, as on Windows
for name in ("getuid", "geteuid", "getgid", "fork", "setsid", "killpg", "getpgid"):
    if hasattr(os, name):
        delattr(os, name)
sys.path.insert(0, sys.argv[1])
import ipc_platform

class Msvcrt:
    LK_NBLCK, LK_UNLCK = 2, 0
    def locking(self, fd, mode, n):
        pass
ipc_platform.is_windows = lambda: True
ipc_platform.msvcrt = Msvcrt()
import contextlib, store
# os.name cannot be faked on Linux, so Store would take its POSIX fcntl branch (halted
# above). The Windows branch is msvcrt byte-locking, as faked here; the clean-shutdown
# ledger (shutdown_plan, written by the GTK-free portal_host_core) is the writer this
# startup/shutdown path now reaches.
store.Store._advisory_lock = contextlib.contextmanager(lambda self: (yield))
import local_api_transport, sc_core_daemon
sys.platform = 'win32'  # imports done: runtime Linux-only guards (version receipts) must skip
path = ipc_platform.default_endpoint_path()
stop = threading.Event()

def probe():
    for _ in range(1200):  # up to 60 s: imports are slow on a loaded runner
        try:
            reply = local_api_transport.request(path, "status")
            print("STATUS", reply["ok"], flush=True)
            break
        except (OSError, ConnectionError):
            stop.wait(0.05)
    stop.set()

threading.Thread(target=probe, daemon=True).start()
print("EXIT", sc_core_daemon.run(stop=stop), flush=True)
'''


def test_daemon_starts_serves_and_stops_with_no_posix_modules_or_getuid(tmp_path):
    """The reported bug: ``--core`` crashed at startup on Windows (getuid, AF_UNIX, no lock)."""
    import subprocess
    import pathlib
    src = str(pathlib.Path(__file__).resolve().parents[1] / "src")
    env = {**os.environ, "LOCALAPPDATA": str(tmp_path / "Local"), "HOME": str(tmp_path),
           "XDG_STATE_HOME": str(tmp_path / "state"), "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
           "XDG_CACHE_HOME": str(tmp_path / "cache"), "SMOOTHCAST_PORTAL_BIND": "",
           "SMOOTHCAST_RECEIVER": ""}
    done = subprocess.run([sys.executable, "-c", _DAEMON_SCRIPT, src], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=180)
    assert "STATUS True" in done.stdout and "EXIT 0" in done.stdout, (done.stdout, done.stderr[-2000:])
