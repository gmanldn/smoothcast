from pathlib import Path
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from growing_file import Cancelled, MAX_READ, Stalled, Superseded, VerifiedSparse  # noqa: E402
from torrent_frontier import Control  # noqa: E402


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
