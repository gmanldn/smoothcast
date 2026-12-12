"""Peer-credential lookup for the local API transport: platform branches and failure modes."""
from __future__ import annotations

from pathlib import Path
import socket
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import local_api_guard as g  # noqa: E402


class Conn:
    def __init__(self, raw=b"", exc=None):
        self.raw, self.exc, self.calls = raw, exc, []

    def getsockopt(self, level, name, size):
        self.calls.append((level, name, size))
        if self.exc:
            raise self.exc
        return self.raw


def test_windows_has_no_peer_uid_and_never_asks_the_socket(monkeypatch):
    monkeypatch.setattr(g.ipc_platform, "is_windows", lambda: True)
    conn = Conn(struct.pack("3I", 1, 1000, 1))
    assert g.peer_uid(conn) is None
    assert conn.calls == []


def test_so_peercred_returns_the_uid_field_not_pid_or_gid(monkeypatch):
    monkeypatch.setattr(g.ipc_platform, "is_windows", lambda: False)
    monkeypatch.setattr(g.socket, "SO_PEERCRED", 17, raising=False)
    conn = Conn(struct.pack("3I", 4242, 1000, 77))
    assert g.peer_uid(conn) == 1000
    assert conn.calls == [(socket.SOL_SOCKET, 17, struct.calcsize("3I"))]


def test_a_large_unsigned_uid_is_not_negative(monkeypatch):
    monkeypatch.setattr(g.ipc_platform, "is_windows", lambda: False)
    monkeypatch.setattr(g.socket, "SO_PEERCRED", 17, raising=False)
    assert g.peer_uid(Conn(struct.pack("3I", 1, 4294967294, 1))) == 4294967294


def test_bsd_local_peercred_reads_the_uid_after_the_version_word(monkeypatch):
    monkeypatch.setattr(g.ipc_platform, "is_windows", lambda: False)
    monkeypatch.delattr(g.socket, "SO_PEERCRED", raising=False)
    raw = struct.pack("=II", 0, 501) + b"\0" * 68
    conn = Conn(raw)
    assert g.peer_uid(conn) == 501
    assert conn.calls == [(0, 0x001, 76)]


def test_socket_errors_and_short_replies_mean_unknown_not_a_crash(monkeypatch):
    monkeypatch.setattr(g.ipc_platform, "is_windows", lambda: False)
    monkeypatch.setattr(g.socket, "SO_PEERCRED", 17, raising=False)
    assert g.peer_uid(Conn(exc=OSError("closed"))) is None
    assert g.peer_uid(Conn(raw=b"\0\0")) is None
    monkeypatch.delattr(g.socket, "SO_PEERCRED", raising=False)
    assert g.peer_uid(Conn(exc=OSError("closed"))) is None
    assert g.peer_uid(Conn(raw=b"\0\0")) is None


def test_lock_helper_delegates_and_already_running_is_reexported(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(g.ipc_platform, "acquire_lock", lambda path: seen.append(path) or 7)
    assert g._acquire_lock(tmp_path / "x.lock") == 7 and seen == [tmp_path / "x.lock"]
    assert g.AlreadyRunning is g.ipc_platform.AlreadyRunning
