from pathlib import Path
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.client
import time
import urllib.error
import urllib.request

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from growing_file import Cancelled, MAX_READ, Stalled, Superseded, VerifiedSparse
from growing_http import GrowingServer
import torrent_arrival
from torrent_arrival import ArrivingFile
from torrent_frontier import Control


class Engine:
    def __init__(self):
        self.cv = threading.Condition()
        self.control = Control(4, 24, b"\xa4")  # global pieces 0, 2, 5 verified
        self.active = True
        self.cancelled = False
        self.reads = []
        self.requests = []
        self.source = VerifiedSparse(20, 2, 24, 4, control=lambda: self.control,
                                     read_at=self.read, demand=self.request,
                                     active=lambda: self.active, cancelled=lambda: self.cancelled,
                                     changed=self.cv)

    def read(self, pos, n):
        self.reads.append((pos, n))
        return bytes([pos]) * n

    def request(self, pos, n):
        with self.cv:
            self.requests.append((pos, n))
            self.cv.notify_all()

    def publish(self, field):
        with self.cv:
            self.control = Control(4, 24, field)
            self.cv.notify_all()


def test_sparse_index_and_shared_boundary_are_exact():
    e = Engine()
    assert e.source.read_verified(0, 2) == b"\0\0"
    assert e.source.read_verified(1, 2) is None  # straddles missing piece 1
    assert e.source.read_verified(6, 4) == b"\x06" * 4
    assert e.source.read_verified(18, 2) == b"\x12" * 2
    assert e.reads == [(0, 2), (6, 4), (18, 2)]
    assert e.requests == []


def test_missing_range_is_demanded_once_and_never_eof():
    e = Engine()
    with pytest.raises(Stalled):
        e.source.read(2, 4, wait=0.03)
    assert e.requests == [(2, 4)] and e.reads == []
    assert e.source.read(20, 10) == b""
    assert e.source.read(18, 10) == b"\x12" * 2


def test_independent_waiting_readers_wake_on_out_of_order_pieces():
    e = Engine()
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(e.source.read, 2, 4, wait=2)
        b = pool.submit(e.source.read, 10, 4, wait=2)
        with e.cv:
            assert e.cv.wait_for(lambda: len(e.requests) == 2, timeout=1)
        e.publish(b"\xb4")  # piece 3 arrives first
        assert b.result(timeout=1) == b"\x0a" * 4
        assert not a.done()
        e.publish(b"\xf4")
        assert a.result(timeout=1) == b"\x02" * 4
    assert sorted(e.requests) == [(2, 4), (10, 4)]


@pytest.mark.parametrize("attribute,error", [("active", Superseded), ("cancelled", Cancelled)])
def test_waiters_and_even_eof_are_fenced(attribute, error):
    e = Engine()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(e.source.read, 2, 4, wait=2)
        with e.cv:
            assert e.cv.wait_for(lambda: bool(e.requests), timeout=1)
            setattr(e, attribute, attribute == "cancelled")
            e.cv.notify_all()
        with pytest.raises(error):
            future.result(timeout=1)
    with pytest.raises(error):
        e.source.read(20, 1)
    assert e.reads == []


def test_wrong_snapshot_geometry_and_short_verified_reads_fail_closed():
    e = Engine()
    e.control = Control(8, 24, b"\xff")
    assert e.source.read_verified(0, 2) is None
    assert not e.reads
    e.publish(b"\xff")
    e.source._read_at = lambda pos, n: b""
    with pytest.raises(Superseded):
        e.source.read(0, 2)


def test_range_and_timeout_validation():
    e = Engine()
    for pos, n in [(-1, 1), (0, 0), (0, MAX_READ + 1), (19, 2), (True, 1)]:
        with pytest.raises(ValueError):
            e.source.read_verified(pos, n)
    with pytest.raises(ValueError):
        e.source.read(0, 1, wait=float("inf"))
    with pytest.raises(ValueError):
        e.source.read(0, 0)
    assert not e.reads and not e.requests


MOVIE = bytes(range(1, 41))  # no zeros, so a served hole is visible


def arriving(path, offset=0, **kwargs):
    """A sparse download of MOVIE in 8-byte pieces, ``offset`` bytes into its torrent."""
    torrent = b"n" * offset + MOVIE
    hashes = b"".join(hashlib.sha1(torrent[p:p + 8]).digest() for p in range(0, len(torrent), 8))
    with path.open("wb") as stream:
        stream.truncate(len(MOVIE))
    return ArrivingFile(path, size=len(MOVIE), offset=offset, torrent_size=len(torrent),
                        piece_length=8, piece_hashes=hashes, **kwargs)


def land(path, pos, data):
    with path.open("r+b") as stream:
        stream.seek(pos)
        stream.write(data)


def test_arriving_file_serves_only_pieces_matching_their_hash(tmp_path):
    path = tmp_path / "movie.mkv"
    source = arriving(path)
    land(path, 0, MOVIE[:8])
    land(path, 8, b"x" * 8)  # corrupt peer data
    assert source.read(0, 8, wait=5) == MOVIE[:8]
    for pos in (8, 16):  # corrupt, then a hole
        with pytest.raises(Stalled):
            source.read(pos, 8, wait=0.05)
    land(path, 8, MOVIE[8:16])
    source.refresh()
    assert source.read_verified(0, 16) == MOVIE[:16]
    assert source.read_verified(16, 8) is None
    assert source.read(40, 8) == b""


def test_arriving_file_wakes_two_readers_as_pieces_land(tmp_path):
    path = tmp_path / "movie.mkv"
    source = arriving(path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        head = pool.submit(source.read, 0, 8, wait=5)
        tail = pool.submit(source.read, 32, 8, wait=5)
        for pos, future in ((32, tail), (0, head)):
            land(path, pos, MOVIE[pos:pos + 8])
            while not future.done():
                source.refresh()
                time.sleep(0.01)
            assert future.result() == MOVIE[pos:pos + 8]


def test_arriving_file_refresh_budget_reaches_later_pieces(tmp_path, monkeypatch):
    monkeypatch.setattr(torrent_arrival, "REFRESH_BYTES", 8)
    path = tmp_path / "movie.mkv"
    source = arriving(path)
    for pos in (0, 8):
        with pytest.raises(Stalled):
            source.read(pos, 8, wait=0.05)
    land(path, 8, MOVIE[8:16])
    source.refresh()
    source.refresh()
    assert source.read_verified(8, 8) == MOVIE[8:16]


def test_arriving_file_shared_boundary_pieces_stay_unreadable(tmp_path):
    path = tmp_path / "movie.mkv"
    source = arriving(path, offset=4)
    land(path, 0, MOVIE)
    with pytest.raises(Stalled):
        source.read(0, 4, wait=0.05)  # piece 0 also holds the neighbouring file
    assert source.read(4, 8, wait=5) == MOVIE[4:12]


def test_arriving_file_refuses_a_swapped_or_linked_file_and_fences(tmp_path):
    path = tmp_path / "movie.mkv"
    cancelled = []
    source = arriving(path, cancelled=lambda: bool(cancelled))
    land(path, 0, MOVIE)
    assert source.read(0, 8, wait=5) == MOVIE[:8]
    path.rename(tmp_path / "moved")
    path.write_bytes(b"z" * 40)
    with pytest.raises(Superseded):
        source.read(0, 8, wait=0.05)
    path.unlink()
    path.symlink_to(tmp_path / "moved")
    with pytest.raises(Superseded):
        source.read(0, 8, wait=0.05)
    source.close()
    with pytest.raises(Superseded):
        source.read(40, 1)
    cancelled.append(True)
    with pytest.raises(Cancelled):
        source.read(0, 8)


def test_arriving_file_http_ranges(tmp_path):
    path = tmp_path / "movie.mkv"
    source = arriving(path)
    land(path, 32, MOVIE[32:])
    server = GrowingServer(wait=0.2, stall=0.3)
    server.start()
    try:
        url = server.add(source)

        def get(value):
            return urllib.request.urlopen(
                urllib.request.Request(url, headers={"Range": value}), timeout=5)

        with get("bytes=-8") as response:
            assert response.status == 206 and response.read() == MOVIE[32:]
        with pytest.raises(urllib.error.HTTPError) as refused:
            get("bytes=40-")
        assert refused.value.code == 416
        with get("bytes=16-23") as response, pytest.raises(http.client.IncompleteRead) as short:
            response.read()
        assert short.value.partial == b""
    finally:
        server.close()
