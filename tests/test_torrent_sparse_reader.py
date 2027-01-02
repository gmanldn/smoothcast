from pathlib import Path
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.client
import time
from types import SimpleNamespace
import urllib.error
import urllib.request

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from growing_file import Cancelled, MAX_READ, Stalled, Superseded, VerifiedSparse
from growing_http import GrowingServer
import link_acquisition as la
import link_worker_stand_in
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


def test_a_reader_already_out_of_time_still_demands_the_range():
    e = Engine()
    with pytest.raises(Stalled):
        e.source.read(2, 4, wait=0)
    assert e.requests == [(2, 4)]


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


def shared(tmp_path, before=(5, 2), after=(6,)):
    """MOVIE in 8-byte pieces between other files of the same torrent."""
    parts = [bytes([65 + i]) * n for i, n in enumerate((*before, len(MOVIE), *after))]
    parts[len(before)] = MOVIE
    torrent = b"".join(parts)
    hashes = b"".join(hashlib.sha1(torrent[p:p + 8]).digest() for p in range(0, len(torrent), 8))
    layout = [(tmp_path / f"file{i}", sum(map(len, parts[:i])), len(part))
              for i, part in enumerate(parts)]
    path, offset, size = layout.pop(len(before))
    path.write_bytes(MOVIE)
    source = ArrivingFile(path, size=size, offset=offset, torrent_size=len(torrent),
                          piece_length=8, piece_hashes=hashes, neighbours=layout)
    others = [(item[0], data) for item, data in
              zip(layout, parts[:len(before)] + parts[len(before) + 1:])]
    return source, others


def unreadable(source, pos, size):
    with pytest.raises(Stalled):
        source.read(pos, size, wait=0.05)


def test_arriving_file_verifies_shared_pieces_with_neighbour_bytes(tmp_path):
    source, others = shared(tmp_path)  # piece 0 spans three files, the last piece two
    unreadable(source, 0, 1)
    unreadable(source, 39, 1)
    for path, data in others:
        path.write_bytes(data)
    source.refresh()
    assert source.read_verified(0, 40) is None  # middle pieces were never demanded
    assert source.read_verified(0, 1) == MOVIE[:1]
    assert source.read_verified(39, 1) == MOVIE[39:]
    assert source.read(0, 40, wait=5) == MOVIE


@pytest.mark.parametrize("damage", ["absent", "short", "hole", "corrupt", "link"])
def test_arriving_file_keeps_shared_piece_shut_without_real_neighbour_bytes(tmp_path, damage):
    source, others = shared(tmp_path)
    for path, data in others:
        path.write_bytes(data)
    path, data = others[0]
    if damage == "absent":
        path.unlink()
    elif damage == "short":
        path.write_bytes(data[:-1])
    elif damage == "hole":
        path.write_bytes(bytes(len(data)))
    elif damage == "corrupt":
        path.write_bytes(b"x" + data[1:])
    else:
        path.rename(tmp_path / "real")
        path.symlink_to(tmp_path / "real")
    unreadable(source, 0, 1)
    assert source.read(1, 8, wait=5) == MOVIE[1:9]  # the piece wholly inside the file


def multi_file_torrent():
    """``(metadata, infohash, contents)``: MOVIE unaligned between two other files."""
    contents = {b"a.txt": b"A" * 5, b"movie.mkv": MOVIE, b"z.txt": b"Z" * 6}
    torrent = b"".join(contents.values())
    hashes = b"".join(hashlib.sha1(torrent[p:p + 8]).digest() for p in range(0, len(torrent), 8))
    files = b"".join(b"d6:lengthi%de4:pathl%d:%see" % (len(data), len(name), name)
                     for name, data in contents.items())
    info = (b"d5:filesl" + files + b"e4:name1:t12:piece lengthi8e6:pieces%d:" % len(hashes)
            + hashes + b"e")
    return b"d4:info" + info + b"e", hashlib.sha1(info).hexdigest(), contents


class Download:
    """The real provider and ``LinkJobs``, with aria2c replaced by files written in place."""

    def __init__(self, root, monkeypatch):
        self.metadata, digest, self.contents = multi_file_torrent()
        self.url = "magnet:?xt=urn:btih:" + digest
        self.digest, self.root = digest, root
        self.running, self.release = threading.Event(), threading.Event()
        self.fail = False
        self.delivered = []
        self.provider = la.CommandProvider(("magnet",))
        self.provider.launcher = self.provider.probe = "/trusted/tool"
        self.provider.tools["magnet"] = "/trusted/aria2c"
        monkeypatch.setattr(self.provider, "_isolation_verified", lambda kind: True)
        link_worker_stand_in.install(monkeypatch, self.provider, self.run)
        monkeypatch.setattr(la.media_probe_runner, "_ffprobe_cancellable",
                            lambda *a, **kw: SimpleNamespace(returncode=0, stdout='{"streams": [{"codec_type": "video"}]}'))
        self.jobs = self.open()

    def open(self):
        return la.LinkJobs(self.root, self.provider, self.deliver, lambda owner: True)

    def deliver(self, owner, path):
        self.delivered.append((path.read_bytes(), list(self.jobs._arriving)))

    def run(self, tool, args, directory, cancelled, progress, deadline, watch=None, needed=0,
            retune=None, started=None, peers=None):
        if "--bt-metadata-only=true" in args:
            (directory / (self.digest + ".torrent")).write_bytes(self.metadata)
            return
        folder = directory / "payload" / "t"
        folder.mkdir()
        for name, data in self.contents.items():
            (folder / name.decode()).write_bytes(data)
        watch()
        self.running.set()
        while not self.release.wait(0.01):
            if cancelled():
                raise la.LinkError(409, "cancelled")
        if self.fail:
            raise la.LinkError(502, "failed")

    def start(self, request="r1"):
        self.running.clear()
        ident = self.jobs.submit("owner", self.url, request)
        assert self.running.wait(10)
        return ident

    def finish(self, worker):
        self.release.set()
        worker.join(10)
        assert not worker.is_alive()


@pytest.mark.parametrize("outcome", ["finished", "failed", "cancelled", "closed"])
def test_link_jobs_close_the_reader_with_the_download(tmp_path, monkeypatch, outcome):
    download = Download(tmp_path, monkeypatch)
    ident = download.start()
    worker = download.jobs._worker
    reader = download.jobs.arriving(ident)
    try:
        assert reader.read(0, 40, wait=5) == MOVIE  # both shared pieces included
        if outcome == "cancelled":
            download.jobs.cancel("owner", ident)
        elif outcome == "closed":
            download.jobs.close()
        if outcome in ("cancelled", "closed"):
            with pytest.raises(Cancelled):
                reader.read(0, 8, wait=5)
            worker.join(10)
        download.fail = outcome == "failed"
    finally:
        download.finish(worker)
    assert download.jobs.arriving(ident) is None
    with pytest.raises(Cancelled if outcome in ("cancelled", "closed") else Superseded):
        reader.read(0, 8, wait=0.05)
    # Handover: the reader is gone before the finished file reaches the queue.
    assert download.delivered == ([(MOVIE, [])] if outcome == "finished" else [])
    download.jobs.close()


def test_link_jobs_restart_reads_only_from_a_new_download(tmp_path, monkeypatch):
    download = Download(tmp_path, monkeypatch)
    first = download.start()
    worker, stale = download.jobs._worker, download.jobs.arriving(first)
    download.jobs.close()
    download.finish(worker)
    download.release.clear()
    download.jobs = download.open()
    assert download.jobs.arriving(first) is None
    second = download.start("r2")
    worker = download.jobs._worker
    try:
        fresh = download.jobs.arriving(second)
        assert fresh is not stale and fresh.read(0, 40, wait=5) == MOVIE
        with pytest.raises(Cancelled):
            stale.read(0, 8, wait=0.05)
    finally:
        download.finish(worker)
        download.jobs.close()
