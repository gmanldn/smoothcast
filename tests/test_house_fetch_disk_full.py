"""A full disk during a peer copy is reported as such, not retried, and leaves no partial (#5144)."""
from __future__ import annotations

import errno
import io
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import house_fetch as hf

KEY = "qh:" + "a" * 32
BODY = b"x" * 5000


class _Reply:
    status = 200

    def __init__(self):
        self._io = io.BytesIO(BODY)

    def getheader(self, name):
        return str(len(BODY)) if name == "Content-Length" else None

    def read(self, n=-1):
        return self._io.read(n)


class _Conn:
    attempts = 0

    def __init__(self, *a, **k):
        type(self).attempts += 1

    def request(self, *a, **k):
        pass

    def getresponse(self):
        return _Reply()

    def close(self):
        pass


class _FullDisk(io.BytesIO):
    def write(self, data):
        raise OSError(errno.ENOSPC, "No space left on device")


def _run(tmp_path, monkeypatch):
    _Conn.attempts = 0
    monkeypatch.setattr(hf.egress, "check_url", lambda *a, **k: type("T", (), {"host": "127.0.0.1", "port": 1})())

    def full_open(path, *a, **k):
        Path(path).write_bytes(b"half")  # the partial the failed write leaves behind
        return _FullDisk()

    monkeypatch.setattr(hf, "open", full_open, raising=False)
    return hf.fetch("http://127.0.0.1:1/", KEY, tmp_path, connect=_Conn, min_free=0)


def test_disk_full_while_copying_says_so_and_does_not_retry(tmp_path, monkeypatch):
    with pytest.raises(hf.FetchError) as caught:
        _run(tmp_path, monkeypatch)
    assert "disk space" in str(caught.value)
    assert _Conn.attempts == 1


def test_disk_full_removes_the_partial_copy(tmp_path, monkeypatch):
    part = hf.cache_path(tmp_path, KEY, ".bin").with_name(hf.cache_path(tmp_path, KEY, ".bin").name + ".part")
    with pytest.raises(hf.FetchError):
        _run(tmp_path, monkeypatch)
    assert not part.exists()
