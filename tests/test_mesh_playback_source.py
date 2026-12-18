"""Fast deterministic peer decoder transport contracts (#7954)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from browser_range_source import BLOCK_BYTES
from growing_file import Cancelled, Stalled, Superseded
from mesh_playback_source import open_source

KEY = "qh:" + "a" * 32
TOTAL = 4 * 1024**3
URL = "http://192.168.1.20:666/"


class Reply:
    def __init__(self, start, end, *, generation="boot.file.1", status=206):
        self.status = status
        self.headers = {"Content-Range": f"bytes {start}-{end}/{TOTAL}",
                        "Content-Length": str(end - start + 1),
                        "X-SmoothCast-Generation": generation}
        self.body = b"x" * (end - start + 1)
        self.read_bytes = 0

    def getheader(self, key):
        return self.headers.get(key)

    def read(self, length):
        self.read_bytes += length
        return self.body[:length]


class Wire:
    def __init__(self):
        self.calls = []
        self.closed = []
        self.replies = []
        self.url = URL
        self.origins = ["origin"]
        self.change = lambda reply: None

    def peer_url(self, origin):
        return self.url if origin == "origin" else None

    def peers_with(self, key):
        assert key == KEY
        return self.origins

    def _open(self, url, key, header, head, *, timeout):
        assert url == URL and key == KEY and 0 < timeout <= 5
        start, end = map(int, header.removeprefix("bytes=").split("-"))
        self.calls.append((head, start, end))
        reply = Reply(start, end)
        self.change(reply)
        self.replies.append(reply)
        return SimpleNamespace(close=lambda: self.closed.append(True)), reply


def test_large_peer_source_reads_header_and_tail_without_complete_copy():
    wire = Wire()
    source = open_source(wire, KEY)
    assert source is not None and source.total == TOTAL
    assert wire.calls == [(True, 0, 0)]
    assert wire.replies[0].read_bytes == 0
    assert source.read(0, 12) == b"x" * 12
    assert source.read(8, 4) == b"x" * 4  # cached header block
    assert source.read(TOTAL - 12, 12) == b"x" * 12
    assert wire.calls == [(True, 0, 0), (False, 0, BLOCK_BYTES - 1),
                          (False, TOTAL - BLOCK_BYTES, TOTAL - 1)]
    assert sum(reply.read_bytes for reply in wire.replies) == 2 * BLOCK_BYTES
    assert len(wire.closed) == len(wire.calls)


@pytest.mark.parametrize("header,value", [
    ("X-SmoothCast-Generation", None),
    ("X-SmoothCast-Generation", "changed"),
    ("Content-Range", "bytes 0-1/2"),
    ("Content-Length", "1"),
    ("Content-Encoding", "gzip"),
    ("Transfer-Encoding", "chunked"),
])
def test_changed_generation_or_invalid_framing_retires_source(header, value):
    wire = Wire()
    source = open_source(wire, KEY)
    source.read(0, 1)
    wire.change = lambda reply: reply.headers.update({header: value})
    with pytest.raises(Superseded):
        source.read(BLOCK_BYTES, 1)
    assert wire.replies[-1].read_bytes == 0
    assert len(wire.closed) == len(wire.calls)
    with pytest.raises(Cancelled):
        source.read(0, 1)


def test_removed_peer_rejects_even_cached_reads():
    wire = Wire()
    source = open_source(wire, KEY)
    source.read(0, 1)
    wire.url = None
    with pytest.raises(Superseded):
        source.read(0, 1)
    assert len(wire.calls) == 2


def test_legacy_peer_without_generation_does_not_admit_direct_source():
    wire = Wire()
    wire.change = lambda reply: reply.headers.pop("X-SmoothCast-Generation")
    assert open_source(wire, KEY) is None
    assert len(wire.closed) == 1
    assert not wire.replies[0].read_bytes


def test_short_block_is_not_eof_or_a_successful_cached_read():
    wire = Wire()
    source = open_source(wire, KEY)
    wire.change = lambda reply: setattr(reply, "body", b"x")
    with pytest.raises(Stalled):
        source.read(0, 1)
    wire.change = lambda reply: None
    assert source.read(0, 1) == b"x"
    assert len(wire.calls) == 3 and len(wire.closed) == 3


def test_invalid_key_performs_no_network_io():
    wire = Wire()
    assert open_source(wire, "http://example.com") is None
    assert wire.calls == []


def test_transient_peer_overload_does_not_retire_the_source():
    wire = Wire()
    source = open_source(wire, KEY)
    wire.change = lambda reply: setattr(reply, "status", 503)
    with pytest.raises(Stalled):
        source.read(0, 1)
    wire.change = lambda reply: None
    assert source.read(0, 1) == b"x"
    assert len(wire.closed) == 3
