"""macOS (darwin) branches of the daemon's startup path, driven on any host (#2007).

UNVERIFIED on a real Mac: ``sys.platform`` and the socket primitives are patched, never a
real macOS kernel, ``launchd`` or Finder. What is proven here is the arithmetic and the
decisions the code makes when the darwin primitives answer as documented by Apple:
``LOCAL_PEERCRED`` (``SOL_LOCAL`` = 0, option 1, ``struct xucred`` 76 bytes), the 104 byte
``sun_path`` limit, the missing ``XDG_RUNTIME_DIR``, and ``flock`` as the singleton.
There is no launchd or login-item code in the repository, so none is tested.
"""
import os
from pathlib import Path
import socket
import stat
import struct
import sys

import pytest

import ipc_platform
import local_api_guard
import owner_arbitration

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX primitives")
SUN_PATH_MAX = 104  # struct sockaddr_un.sun_path on macOS, including the NUL


def xucred(uid: int) -> bytes:
    """struct xucred: u_int version, uid_t uid, short ngroups, gid_t groups[16] (76 bytes)."""
    return struct.pack("=IIh2x16I", 0, uid, 1, *([20] * 16))


class DarwinConn:
    def __init__(self, uid: int):
        self.raw, self.calls = xucred(uid), []

    def getsockopt(self, *args):
        self.calls.append(args)
        if args[:2] != (0, 1):
            raise OSError(92, "Protocol not available")  # no SO_PEERCRED on a Mac
        return self.raw


@pytest.fixture
def darwin(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.delattr(socket, "SO_PEERCRED", raising=False)


def test_xucred_layout_is_76_bytes():
    assert len(xucred(501)) == 76


@pytest.mark.parametrize("uid", [0, 501, 2**31 - 1, 2**31, 4294967294])
def test_peer_uid_reads_local_peercred_unsigned(darwin, uid):
    conn = DarwinConn(uid)
    assert local_api_guard.peer_uid(conn) == uid
    assert conn.calls == [(0, 1, 76)]  # SOL_LOCAL, LOCAL_PEERCRED, sizeof(struct xucred)


def test_peer_uid_is_none_when_the_kernel_refuses(darwin):
    class Refusing:
        def getsockopt(self, *args):
            raise OSError(22, "Invalid argument")

    assert local_api_guard.peer_uid(Refusing()) is None


@pytest.mark.parametrize("uid", [1000, 2**31, 4294967294])
def test_linux_so_peercred_uid_is_unsigned_too(monkeypatch, uid):
    monkeypatch.setattr(socket, "SO_PEERCRED", 17, raising=False)

    class Conn:
        def getsockopt(self, *args):
            return struct.pack("=3I", 4242, uid, 100)

    assert local_api_guard.peer_uid(Conn()) == uid


def test_without_xdg_runtime_dir_a_mac_uses_a_short_private_tmp_path(darwin, monkeypatch):
    monkeypatch.setattr(os, "getuid", lambda: 4294967294)
    path = ipc_platform.default_endpoint_path({})
    assert str(path) == "/tmp/smoothcast-4294967294/smoothcast/core.sock"
    assert len(os.fsencode(path)) < SUN_PATH_MAX
    assert len(os.fsencode(path.with_name("core.sock.lock"))) < SUN_PATH_MAX


def test_a_var_folders_runtime_dir_is_too_long_for_sun_path_and_falls_back(darwin):
    tmpdir = "/var/folders/zz/0123456789abcdefghijklmnopqrstuv/T/runtime-dir-with-a-long-name-" + "y" * 30
    path = owner_arbitration.socket_path({"XDG_RUNTIME_DIR": tmpdir})
    assert path.parts[:2] == ("/", "tmp")
    assert len(os.fsencode(path)) < SUN_PATH_MAX


def test_a_runtime_dir_exactly_at_the_limit_is_kept_and_binds_fit():
    runtime = "/r/" + "x" * (ipc_platform.MAX_SOCKET_PATH - len("/r//smoothcast/core.sock"))
    path = ipc_platform.default_endpoint_path({"XDG_RUNTIME_DIR": runtime})
    assert str(path).startswith(runtime) and len(os.fsencode(path)) <= ipc_platform.MAX_SOCKET_PATH
    assert len(os.fsencode(path)) < SUN_PATH_MAX


def test_flock_singleton_second_core_is_refused_and_a_dead_holder_frees_it(tmp_path):
    lock = tmp_path / "core.sock.lock"
    first = ipc_platform.acquire_lock(lock)
    try:
        with pytest.raises(ipc_platform.AlreadyRunning):
            ipc_platform.acquire_lock(lock)  # a separate open file description conflicts, even in-process
    finally:
        ipc_platform.release_lock(first)
    again = ipc_platform.acquire_lock(lock)  # the kernel drops the lock with its holder
    ipc_platform.release_lock(again)


def test_lock_file_is_private_and_not_followed_through_a_symlink(tmp_path):
    lock = tmp_path / "core.sock.lock"
    fd = ipc_platform.acquire_lock(lock)
    ipc_platform.release_lock(fd)
    assert stat.S_IMODE(lock.stat().st_mode) == 0o600
    link = tmp_path / "evil.lock"
    link.symlink_to(tmp_path / "victim")
    with pytest.raises(OSError):  # O_NOFOLLOW: macOS honours it too
        ipc_platform.acquire_lock(link)
    assert not (tmp_path / "victim").exists()


def _stat_as(monkeypatch, victim: Path, **fields):
    """Make ``victim`` look like another user's directory without needing root to chown."""
    real = Path.stat

    def fake(self, *args, **kwargs):
        info = real(self, *args, **kwargs)
        if self == victim:
            values = list(info)
            for name, value in fields.items():
                values[getattr(stat, "ST_" + name.upper())] = value
            return os.stat_result(values)
        return info

    monkeypatch.setattr(Path, "stat", fake)


def test_tmp_fallback_parent_owned_by_another_user_is_refused(tmp_path, monkeypatch):
    shared = tmp_path / "smoothcast-501"  # /tmp is world writable: anyone can pre-create this
    leaf = shared / "smoothcast"
    leaf.mkdir(parents=True, mode=0o700)
    _stat_as(monkeypatch, shared, uid=os.getuid() + 1)
    with pytest.raises(PermissionError):
        ipc_platform.check_private_dir(leaf, os.getuid())


def test_tmp_fallback_parent_open_to_everyone_is_refused(tmp_path):
    shared = tmp_path / "smoothcast-501"
    leaf = shared / "smoothcast"
    leaf.mkdir(parents=True, mode=0o700)
    shared.chmod(0o777)
    user = os.getuid()
    if user == 0:  # the check trusts root's own directories, so root plays another user
        user = 1
        for folder in (shared, leaf):
            os.chown(folder, user, -1)
    with pytest.raises(PermissionError, match="open to all"):
        ipc_platform.check_private_dir(leaf, user)


@pytest.mark.parametrize("mode", [0o755, 0o775, 0o700])
def test_existing_installs_with_a_umask_default_parent_still_start(tmp_path, mode):
    shared = tmp_path / "smoothcast-501"
    leaf = shared / "smoothcast"
    leaf.mkdir(parents=True, mode=0o700)
    shared.chmod(mode)
    ipc_platform.check_private_dir(leaf, os.getuid())


def test_launcher_ignores_an_endpoint_file_in_a_directory_it_cannot_trust(tmp_path, monkeypatch):
    import daemon_launch

    leaf = tmp_path / "smoothcast"
    leaf.mkdir(mode=0o700)
    endpoint = daemon_launch.write_endpoint("http://127.0.0.1:9/", None, path=leaf / "core.json",
                                            pid=os.getpid())
    assert daemon_launch.read_endpoint(endpoint)["url"] == "http://127.0.0.1:9/"
    _stat_as(monkeypatch, leaf, uid=os.getuid() + 1)  # a planted file in someone else's directory
    assert daemon_launch.read_endpoint(endpoint) is None
