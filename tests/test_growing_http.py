import http.client
import socket
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from growing_file import Growing
from growing_http import GrowingServer

DATA = bytes(range(256)) * 4096  # 1 MiB


@pytest.fixture
def served(tmp_path):
    g = Growing(str(tmp_path / "p.partial"), len(DATA), "id")
    srv = GrowingServer(wait=2.0, stall=3.0)
    srv.start()
    yield g, srv, srv.add(g)
    srv.close()


@pytest.fixture
def served_short_wait(tmp_path):
    # Same server with a short read wait so stall tests do not spend the
    # production-length wait in real time.
    g = Growing(str(tmp_path / "p.partial"), len(DATA), "id")
    srv = GrowingServer(wait=0.2, stall=0.3)
    srv.start()
    yield g, srv, srv.add(g)
    srv.close()


def _get(url, rng=None):
    req = urllib.request.Request(url, headers={"Range": rng} if rng else {})
    return urllib.request.urlopen(req, timeout=10)


def test_read_blocks_until_bytes_arrive_instead_of_eof(served):
    g, _srv, url = served
    g.append(DATA[:100_000], 0, "id")

    def feed():
        threading.Event().wait(0.4)  # upload pauses; the reader must wait, not see EOF
        g.append(DATA[100_000:], 100_000, "id")
    threading.Thread(target=feed, daemon=True).start()
    assert _get(url).read() == DATA


def test_range_seek_into_arrived_bytes(served):
    g, _srv, url = served
    g.append(DATA, 0, "id")
    r = _get(url, "bytes=1000-1999")
    assert r.status == 206 and r.read() == DATA[1000:2000]
    assert r.headers["Content-Range"] == f"bytes 1000-1999/{len(DATA)}"


def test_unknown_token_and_bad_range(served):
    _g, srv, url = served
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(url + "x")
    assert e.value.code == 404
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(url, f"bytes={len(DATA)}-")
    assert e.value.code == 416
    srv.remove(url)
    with pytest.raises(urllib.error.HTTPError):
        _get(url)


def test_stalled_upload_ends_body_short_not_silently_complete(served_short_wait):
    g, _srv, url = served_short_wait
    g.append(DATA[:1000], 0, "id")
    r = _get(url)
    with pytest.raises(http.client.IncompleteRead) as exc:
        r.read()
    assert exc.value.partial == DATA[:1000]


def test_cancel_stops_readers(served):
    g, _srv, url = served
    g.append(DATA[:10], 0, "id")
    threading.Timer(0.3, g.cancel).start()
    t0 = time.monotonic()
    with pytest.raises((http.client.HTTPException, OSError)):
        _get(url).read()
    assert time.monotonic() - t0 < 5


def test_binds_loopback_only(served):
    assert served[1].server_address[0] == "127.0.0.1"


def test_unexpected_source_eof_closes_keepalive_response(served):
    g, _srv, url = served
    g.append(DATA, 0, "id")
    # A file removed/truncated after the producer publishes its watermark
    # must not strand a Range client until its socket timeout.
    with open(g.path, "r+b") as f:
        f.truncate(2000)
    # urllib sends Connection: close, hiding this HTTP/1.1 keepalive bug.
    from urllib.parse import urlsplit

    target = urlsplit(url)
    conn = http.client.HTTPConnection(target.hostname, target.port, timeout=2)
    try:
        conn.request("GET", target.path, headers={"Range": "bytes=1000-2999"})
        with conn.getresponse() as response:
            assert response.status == 206
            assert response.headers["Content-Length"] == "2000"
            with pytest.raises(http.client.IncompleteRead) as exc:
                response.read()
            assert exc.value.partial == DATA[1000:2000]
    finally:
        conn.close()


def test_stalled_readers_are_bounded_and_release_capacity(monkeypatch, tmp_path):
    from urllib.parse import urlsplit

    import growing_http

    monkeypatch.setattr(growing_http, "MAX_READERS", 1)
    srv = GrowingServer(wait=1)
    g = Growing(str(tmp_path / "slow.partial"), len(DATA), "id")
    target = urlsplit(srv.add(g))
    srv.start()

    def connect():
        return http.client.HTTPConnection(target.hostname, target.port, timeout=3)

    first, excess = connect(), connect()
    try:
        first.request("GET", target.path, headers={"Connection": "close"})
        response = first.getresponse()
        excess.request("HEAD", target.path)
        # RemoteDisconnected is a ConnectionResetError; macOS surfaces the bare reset and
        # Windows a ConnectionAbortedError. All are ConnectionError: the reader was refused.
        with pytest.raises(ConnectionError):
            excess.getresponse()

        g.append(DATA, 0, "id")
        assert response.read() == DATA
        deadline = time.monotonic() + 2
        while True:
            excess.request("HEAD", target.path)
            try:
                assert excess.getresponse().status == 200
                break
            except ConnectionError:
                assert time.monotonic() < deadline
                time.sleep(0.01)
    finally:
        first.close()
        excess.close()
        srv.close()


def test_default_reader_wait_outlasts_a_ten_second_upload_pause():
    # The default read wait/stall must exceed the longest tolerated uploader
    # pause; the behaviour is covered at 1:20 scale below without real sleeping.
    import growing_http
    assert growing_http.READ_WAIT_SECONDS > 11
    assert GrowingServer().stall > 11


def test_reader_survives_an_upload_pause_shorter_than_its_wait(tmp_path):
    g = Growing(str(tmp_path / "paused.partial"), len(DATA), "id")
    g.append(DATA[:1000], 0, "id")
    srv = GrowingServer(wait=2.0, stall=3.0)
    url = srv.add(g)
    srv.start()
    try:
        with _get(url) as response:
            assert response.read(1000) == DATA[:1000]
            threading.Event().wait(0.6)
            g.append(DATA[1000:], 1000, "id")
            assert response.read() == DATA[1000:]
    finally:
        srv.close()


@pytest.mark.parametrize("changed", [False, True])
def test_partial_file_fails_far_ahead_probe_at_once_but_waits_near_frontier(tmp_path, changed):
    # #2303: a Matroska tail probe on an arriving upload must not hold FFmpeg
    # for the whole read wait (it outlasted the 15 s no-segments watchdog).
    import growing_http

    total = growing_http.FAR_AHEAD_BYTES * 2
    path = tmp_path / "arriving.partial"
    path.write_bytes(b"x" * 1000)
    cond = threading.Condition() if changed else None
    state = {"received": 1000}
    src = growing_http.PartialFile(path, total, lambda: (state["received"], time.time()),
                                   changed=cond)
    started = time.monotonic()
    with pytest.raises(growing_http.NotYetArrived):
        src.read(total - 888, 888, wait=5.0, stall=30.0)
    assert time.monotonic() - started < 4.0  # well under the 5 s wait: proves the early exit, load-tolerant (#699)

    def arrive():
        threading.Event().wait(0.3)
        with path.open("ab") as f:
            f.write(b"y" * 1000)
        if cond is None:
            state["received"] = 2000
            return
        with cond:
            state["received"] = 2000
            cond.notify_all()

    threading.Thread(target=arrive, daemon=True).start()
    assert src.read(1500, 100, wait=5.0, stall=30.0) == b"y" * 100


def test_partial_file_fetches_far_ahead_index_from_serving_uploader(tmp_path):
    # #2303: with the uploader serving ranges, the tail index arrives at once
    # instead of being skipped, so duration and seeking are known from the start.
    import growing_http
    from browser_range_transport import RangeSession

    total = growing_http.FAR_AHEAD_BYTES * 2
    tail = bytes(range(256)) * 4
    path = tmp_path / "arriving.partial"
    path.write_bytes(b"h" * 1000)
    session = RangeSession("a" * 64, total)
    src = growing_http.PartialFile(path, total, lambda: (1000, time.time()))
    src.index = session
    assert not session.serving()            # page not polling yet: fail fast
    with pytest.raises(growing_http.NotYetArrived):
        src.read(total - len(tail), len(tail), wait=2.0)

    stop = threading.Event()

    def browser():
        while not stop.is_set():
            request = session.poll("a" * 64)
            if request is None:
                time.sleep(0.01)
                continue
            start = request["offset"] - (total - len(tail))
            block = (b"\0" * max(0, -start) + tail)[max(0, start):][:request["length"]]
            session.reply("a" * 64, request["id"], block.rjust(request["length"], b"\0"))

    session.poll("a" * 64)
    worker = threading.Thread(target=browser, daemon=True)
    worker.start()
    try:
        assert session.serving()
        started = time.monotonic()
        assert src.read(total - len(tail), len(tail), wait=30.0) == tail
        assert time.monotonic() - started < 10.0   # not served would cost the full 30 s
        assert src.read(0, 4, wait=2.0) == b"hhhh"   # arrived bytes still come from disk
    finally:
        stop.set()
        session.close()
    assert not session.serving()


def test_index_read_waits_briefly_for_the_pages_first_poll(tmp_path):
    # The decoder may probe the tail before the chunk receipt reaches the page.
    import growing_http
    from browser_range_transport import RangeSession

    total = growing_http.FAR_AHEAD_BYTES * 2
    path = tmp_path / "arriving.partial"
    path.write_bytes(b"h" * 10)
    session = RangeSession("b" * 64, total)
    src = growing_http.PartialFile(path, total, lambda: (10, time.time()),
                                   changed=threading.Condition())
    src.index = session

    def late_page():
        threading.Event().wait(0.5)
        while True:
            request = session.poll("b" * 64)
            if request is not None:
                session.reply("b" * 64, request["id"], b"t" * request["length"])
                return
            time.sleep(0.01)

    threading.Thread(target=late_page, daemon=True).start()
    try:
        assert src.read(total - 100, 100, wait=5.0) == b"t" * 100
    finally:
        session.close()


def _raw_get(url, *, rcvbuf=32 * 1024):
    from urllib.parse import urlsplit

    target = urlsplit(url)
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
    sock.settimeout(10)
    sock.connect((target.hostname, target.port))
    sock.sendall(f"GET {target.path} HTTP/1.1\r\nHost: x\r\n"
                 "Connection: close\r\n\r\n".encode())
    return sock


# What macOS keeps as the receive buffer whatever is asked (run 52659571893).
MACOS_RECEIVE_BUFFER = 406_208


def _wait_for(rate, *, elsewhere):
    """The shortest read wait that can tell a reader at *rate* from a stopped one.

    macOS reopens a full receive window late: 245,760 of those bytes were read
    with nothing accepted (#9797), and only an empty buffer is sure to reopen it.
    Half as long again covers a late window update.
    """
    if sys.platform != "darwin":
        return elsewhere
    return 1.5 * MACOS_RECEIVE_BUFFER / rate


def _drain(sock, srv, *, size, rate=None):
    """Read to EOF at *rate* bytes/s; also describe the run for a failure message.

    Paced against the clock, not by a fixed sleep per read: hosted macOS sleeps
    overshot so far that the readers ran at a fifth of their rate (#9973).
    """
    received, reads, waiting, longest = bytearray(), 0, 0.0, 0.0
    started = time.monotonic()
    arrivals = [(started, 0)]
    while True:
        before = time.monotonic()
        data = sock.recv(size)
        blocked = time.monotonic() - before
        waiting, longest = waiting + blocked, max(longest, blocked)
        if not data:
            break
        received += data
        reads += 1
        arrivals.append((time.monotonic(), len(data)))
        if rate:
            time.sleep(max(0.0, len(received) / rate - (time.monotonic() - started)))
    gap = max((b[0] - a[0] for a, b in zip(arrivals, arrivals[1:])), default=0.0)
    last_wait = [sum(n for at, n in arrivals if why["at"] - srv.wait <= at <= why["at"])
                 for why in srv.give_ups]
    rcvbuf = sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)
    return received, (
        f"received {len(received)} bytes in {time.monotonic() - started:.2f}s, "
        f"{reads} reads, {waiting:.2f}s blocked in recv (longest {longest:.2f}s), "
        f"longest gap between reads {gap:.2f}s, read in the server's last wait "
        f"{last_wait}, receive buffer {rcvbuf}; server gave up: {list(srv.give_ups)}")


def test_slow_but_steady_reader_receives_the_whole_body(tmp_path):
    # A reader that keeps consuming, just slower than CHUNK per read-wait
    # (low-bitrate media under -readrate), must not be cut off mid-body (#3042).
    import os

    rate = 650 * 1024
    body = os.urandom(3 * 1024 * 1024)
    g = Growing(str(tmp_path / "slow.partial"), len(body), "id")
    g.append(body, 0, "id")
    srv = GrowingServer(wait=_wait_for(rate, elsewhere=0.5))
    url = srv.add(g)
    srv.start()
    # Not the 32 KiB default: that is two loopback segments on macOS, where the
    # body stopped at the same byte on two runs (51516144713, 51594839167).
    sock = _raw_get(url, rcvbuf=64 * 1024)
    try:  # each 1 MiB chunk takes about 3 read-waits, and longer than one on macOS
        received, report = _drain(sock, srv, size=16 * 1024, rate=rate)
    finally:
        sock.close()
        srv.close()
    assert received.endswith(body), f"body of {len(body)} cut off: {report}"


def test_reader_slower_than_the_writable_threshold_is_not_dropped(tmp_path):
    # Linux reports a full send buffer writable only once about a third of it is
    # free; this reader takes longer than one read wait to free that much while
    # never pausing for more than a fraction of it (#9916).
    import os

    rate = 100 * 1024
    # macOS buffers over half a MiB, so only the second 1 MiB chunk outlasts its
    # longer wait there; the writable threshold under test is Linux's (#9973).
    body = os.urandom((2048 if sys.platform == "darwin" else 768) * 1024)
    g = Growing(str(tmp_path / "trickle.partial"), len(body), "id")
    g.append(body, 0, "id")
    srv = GrowingServer(wait=_wait_for(rate, elsewhere=0.5))
    url = srv.add(g)
    srv.start()
    sock = _raw_get(url, rcvbuf=16 * 1024)
    try:
        received, report = _drain(sock, srv, size=4 * 1024, rate=rate)
    finally:
        sock.close()
        srv.close()
    assert received.endswith(body), f"body of {len(body)} cut off: {report}"


def test_reader_is_kept_when_the_platform_takes_whole_slices(tmp_path, monkeypatch):
    # Windows send semantics, modelled: a slice is taken whole while the backlog
    # is under the send buffer, otherwise refused. The backlog drains at 160 KiB/s,
    # so acceptance moves a slice at a time and a 64 KiB slice outlasts the wait
    # (run 51931695025 cut after exactly three of them).
    import os

    import growing_http

    real_send = socket.socket.send
    taken, started = [0], []

    def windows_send(sock, data, *args):
        # Only the body sends of this server: headers and the client block.
        if sock.getblocking() or sock.getsockname()[1] != srv.server_address[1]:
            return real_send(sock, data, *args)
        started.append(time.monotonic())
        drained = (time.monotonic() - started[0]) * 160 * 1024
        if taken[0] - drained >= growing_http.SEND_BUFFER:
            raise BlockingIOError
        sock.setblocking(True)
        try:
            sock.sendall(data)
        finally:
            sock.setblocking(False)
        taken[0] += len(data)
        return len(data)

    monkeypatch.setattr(socket.socket, "send", windows_send)
    body = os.urandom(384 * 1024)
    g = Growing(str(tmp_path / "windows.partial"), len(body), "id")
    g.append(body, 0, "id")
    srv = GrowingServer(wait=0.3)
    url = srv.add(g)
    srv.start()
    sock = _raw_get(url)
    try:
        received, report = _drain(sock, srv, size=64 * 1024)
    finally:
        sock.close()
        srv.close()
    assert received.endswith(body), f"body of {len(body)} cut off: {report}"


def test_a_film_is_not_cut_when_its_reader_takes_nothing_for_a_whole_read_wait(tmp_path):
    # FFmpeg at playback speed frees no buffer space the kernel will report for
    # 27 s at 32 kbit/s, longer than the 20 s read wait, and the film ended early
    # (#9797). Same shape at small scale, through the server films are served by.
    import os

    import growing_http

    body = os.urandom(3 * 1024 * 1024)
    g = Growing(str(tmp_path / "quiet.partial"), len(body), "id")
    g.append(body, 0, "id")
    growing_http.shutdown()
    url = growing_http.publish(g)
    srv = growing_http._shared
    srv.wait = 0.3
    sock = _raw_get(url)
    try:
        threading.Event().wait(1.2)  # four read waits with both buffers full
        received, report = _drain(sock, srv, size=64 * 1024)
    finally:
        sock.close()
        growing_http.shutdown()
    assert received.endswith(body), f"body of {len(body)} cut off: {report}"
    # 16 kbit/s speech still empties the ~406 KB macOS receive buffer in time.
    assert srv.send_wait * 2000 > 406_208


def test_a_dropped_reader_leaves_the_reason_on_the_server(tmp_path):
    g = Growing(str(tmp_path / "stopped.partial"), 4 * 1024 * 1024, "id")
    g.append(bytes(4 * 1024 * 1024), 0, "id")
    srv = GrowingServer(wait=0.2)
    url = srv.add(g)
    srv.start()
    sock = _raw_get(url)  # never reads
    try:
        deadline = time.monotonic() + 10
        while not srv.give_ups and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        sock.close()
        srv.close()
    [why] = srv.give_ups
    assert why["reason"] == "TimeoutError('reader stopped')"
    assert 0 < why["body_accepted"] < g.total and why["refusals"]
    assert why["since_last_accept"] >= 0.2


def test_body_is_sent_in_slices_no_larger_than_the_send_slice(tmp_path, monkeypatch):
    # Windows takes a whole buffer in one send and blocks the next until it drains,
    # so a slow reader must never be handed a full CHUNK at once (#9887).
    import os

    import growing_http

    sizes, real_send = [], socket.socket.send

    def recording_send(sock, data, *args):
        sizes.append(len(data))
        return real_send(sock, data, *args)

    monkeypatch.setattr(socket.socket, "send", recording_send)
    body = os.urandom(2 * growing_http.CHUNK)
    g = Growing(str(tmp_path / "sliced.partial"), len(body), "id")
    g.append(body, 0, "id")
    srv = GrowingServer(wait=5.0)
    url = srv.add(g)
    srv.start()
    sock = _raw_get(url)
    received = bytearray()
    try:
        while data := sock.recv(growing_http.CHUNK):
            received += data
    finally:
        sock.close()
        srv.close()
    assert received.endswith(body) and max(sizes) == growing_http.SEND_SLICE


def test_reader_that_stops_reading_is_still_dropped_and_releases_its_slot(
        monkeypatch, tmp_path):
    import os

    import growing_http

    monkeypatch.setattr(growing_http, "MAX_READERS", 1)
    body = os.urandom(8 * 1024 * 1024)
    g = Growing(str(tmp_path / "idle.partial"), len(body), "id")
    g.append(body, 0, "id")
    srv = GrowingServer(wait=0.5)
    url = srv.add(g)
    srv.start()
    idle = _raw_get(url)
    try:
        deadline = time.monotonic() + 8
        while True:  # the idle reader's slot frees within about one read-wait
            try:
                with _get(url, "bytes=0-9") as response:
                    assert response.read() == body[:10]
                break
            except (urllib.error.URLError, ConnectionError, http.client.HTTPException):
                assert time.monotonic() < deadline
                time.sleep(0.05)
    finally:
        idle.close()
        srv.close()


@pytest.mark.parametrize("header,start,end", [
    ("bytes=-20", len(DATA) - 20, len(DATA) - 1),
    ("bytes=-9999999", 0, len(DATA) - 1),
    ("bytes=100-", 100, len(DATA) - 1),
    ("bytes=100-9999999", 100, len(DATA) - 1),
])
def test_range_suffix_and_open_ended_responses(served, header, start, end):
    g, _srv, url = served
    g.append(DATA, 0, "id")
    with _get(url, header) as response:
        assert response.status == 206
        assert response.headers["Content-Range"] == f"bytes {start}-{end}/{len(DATA)}"
        assert int(response.headers["Content-Length"]) == end - start + 1
        assert response.read() == DATA[start:end + 1]


@pytest.mark.parametrize("header", [
    "bytes=-0", "bytes=-", "bytes=4-3", "bytes=0-1,4-5",
    "bytes=-9999999999999999", "items=0-1",
])
def test_invalid_ranges_return_empty_416(served, header):
    _g, _srv, url = served
    with pytest.raises(urllib.error.HTTPError) as exc:
        _get(url, header)
    assert exc.value.code == 416
    assert exc.value.headers["Content-Range"] == f"bytes */{len(DATA)}"
    assert exc.value.read() == b""


def test_verified_sparse_http_tail_and_missing_range():
    from growing_file import VerifiedSparse
    from torrent_frontier import Control

    data = bytes(range(24))
    condition = threading.Condition()
    requests = []
    snapshot = Control(4, 24, b"\x84")  # first and last pieces only

    def demand(pos, n):
        requests.append((pos, n))

    src = VerifiedSparse(24, 0, 24, 4, control=lambda: snapshot,
                         read_at=lambda p, n: data[p:p + n], demand=demand,
                         active=lambda: True, cancelled=lambda: False, changed=condition)
    srv = GrowingServer(wait=0.2, stall=0.2)
    url = srv.add(src)
    srv.start()
    try:
        with _get(url, "bytes=-4") as response:
            assert response.status == 206
            assert response.read() == data[-4:]
        assert requests == []
        with _get(url, "bytes=4-7") as response:
            with pytest.raises(http.client.IncompleteRead) as exc:
                response.read()
            assert exc.value.partial == b""
        assert requests == [(4, 4)]
        with condition:
            snapshot = Control(4, 24, b"\xc4")
            condition.notify_all()
        with _get(url, "bytes=4-7") as response:
            assert response.read() == data[4:8]
        srv.remove(url)
        with pytest.raises(urllib.error.HTTPError) as exc:
            _get(url, "bytes=-4")
        assert exc.value.code == 404
    finally:
        srv.close()


def test_verified_sparse_http_simultaneous_readers_wake_independently():
    from growing_file import VerifiedSparse
    from torrent_frontier import Control

    data = bytes(range(24))
    condition = threading.Condition()
    snapshot = Control(4, 24, b"\x84")  # pieces 0 and 5 only
    src = VerifiedSparse(24, 0, 24, 4, control=lambda: snapshot,
                         read_at=lambda p, n: data[p:p + n], demand=lambda p, n: None,
                         active=lambda: True, cancelled=lambda: False, changed=condition)
    srv = GrowingServer(wait=3.0, stall=3.0)
    url = srv.add(src)
    srv.start()
    results = {}

    def reader(name, rng):
        with _get(url, rng) as response:
            results[name] = response.read()

    threads = [threading.Thread(target=reader, args=("a", "bytes=4-7")),
               threading.Thread(target=reader, args=("b", "bytes=8-11"))]
    try:
        for t in threads:
            t.start()
        threading.Event().wait(0.3)
        assert results == {}                     # both block; no sparse zeros, no EOF
        with condition:
            snapshot = Control(4, 24, b"\xa4")   # piece 2 arrives first
            condition.notify_all()
        threads[1].join(5)
        assert results == {"b": data[8:12]}      # b is served while a still waits
        with condition:
            snapshot = Control(4, 24, b"\xe4")   # then piece 1
            condition.notify_all()
        threads[0].join(5)
        assert results == {"a": data[4:8], "b": data[8:12]}
    finally:
        srv.close()


@pytest.mark.parametrize("changed", [False, True])
def test_admitted_near_tail_index_fetches_without_waiting_for_sequential_upload(tmp_path, changed):
    from growing_http import PartialFile
    from growing_file import Stalled

    path = tmp_path / "near.partial"
    path.write_bytes(b"head")
    condition = threading.Condition() if changed else None
    source = PartialFile(path, 100, lambda: (4, time.time()), changed=condition)
    source.index_bounds = (80, 92)
    calls = []

    class Index:
        live = True

        def is_serving(self):
            return self.live

        def serving(self):
            return self.live

        def read(self, pos, n, **kwargs):
            calls.append((pos, n))
            return b"i" * n

    source.index = Index()
    assert source.read(80, 100, wait=0) == b"i" * 12
    assert source.read(0, 4, wait=0) == b"head"
    for pos in (4, 79, 92):
        with pytest.raises(Stalled):
            source.read(pos, 1, wait=0)
    source.index.live = False
    with pytest.raises(Stalled):
        source.read(80, 1, wait=0)
    assert calls == [(80, 12)]


@pytest.mark.parametrize("changed", [False, True])
def test_cancelled_near_tail_source_never_requests_browser_bytes(tmp_path, changed):
    from growing_http import PartialFile
    from growing_file import Cancelled

    path = tmp_path / "cancelled.partial"
    path.write_bytes(b"head")
    condition = threading.Condition() if changed else None
    source = PartialFile(path, 100, lambda: (4, time.time()), lambda: True, changed=condition)
    source.index_bounds = (80, 92)
    source.index = object()
    with pytest.raises(Cancelled):
        source.read(80, 8, wait=0)


@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("mode", ["closed", "timeout", "not_serving"])
def test_index_read_hands_off_to_completed_upload(tmp_path, changed, mode):
    from growing_http import PartialFile
    from growing_file import Cancelled, Stalled

    data = bytes(range(100))
    path = tmp_path / "handoff.partial"
    path.write_bytes(data[:4])
    state = {"received": 4}
    condition = threading.Condition() if changed else None
    source = PartialFile(path, len(data), lambda: (state["received"], time.time()), changed=condition)
    source.index_bounds = (80, 92)

    def finish():
        path.write_bytes(data)
        state["received"] = len(data)

    class Index:
        def is_serving(self):
            return True

        def serving(self):
            if mode == "not_serving":
                finish()
                return False
            return True

        def read(self, pos, n, **kwargs):
            assert (pos, n) == (80, 12)
            finish()
            raise Cancelled() if mode == "closed" else Stalled()

    source.index = Index()
    assert source.read(80, 100, wait=0) == data[80:92]
    assert source.complete()
    assert source.read(92, 8, wait=0) == data[92:]


@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("mode", ["incomplete", "cancelled", "superseded"])
def test_index_read_does_not_mask_source_failure(tmp_path, changed, mode):
    from growing_http import PartialFile
    from growing_file import Cancelled, Stalled, Superseded

    data = bytes(range(100))
    path = tmp_path / "failed.partial"
    path.write_bytes(data[:4])
    state = {"received": 4, "cancelled": False}
    condition = threading.Condition() if changed else None
    source = PartialFile(path, len(data), lambda: (state["received"], time.time()),
                         lambda: state["cancelled"], changed=condition)
    source.index_bounds = (80, 92)

    class Index:
        def is_serving(self):
            return True

        def serving(self):
            return True

        def read(self, pos, n, **kwargs):
            if mode != "incomplete":
                path.write_bytes(data)
                state["received"] = len(data)
            if mode == "cancelled":
                state["cancelled"] = True
                raise Cancelled()
            if mode == "superseded":
                raise Superseded()
            raise Stalled()

    source.index = Index()
    expected = {"incomplete": Stalled, "cancelled": Cancelled, "superseded": Superseded}[mode]
    with pytest.raises(expected):
        source.read(80, 12, wait=0)


@pytest.mark.parametrize("accepted_before", [0, 3])
def test_zero_byte_send_closes_reader_without_crediting_progress(monkeypatch, accepted_before):
    from collections import deque
    from types import SimpleNamespace

    import growing_http

    conn, peer = socket.socketpair()
    calls = []
    real_send = socket.socket.send

    def send(sock, data, *args):
        if sock is not conn:
            return real_send(sock, data, *args)
        calls.append(len(data))
        if accepted_before and len(calls) == 1:
            return real_send(sock, data[:accepted_before], *args)
        if len(calls) == 1 + bool(accepted_before):
            return 0
        pytest.fail("a zero-byte send must not be retried as progress")

    monkeypatch.setattr(socket.socket, "send", send)
    handler = object.__new__(growing_http._Handler)
    handler.connection = conn
    handler.server = SimpleNamespace(send_wait=300.0, wait=2.0)
    handler._accepted = handler._refusals = 0
    handler._recent = deque(maxlen=4)
    handler._last_accept = -1.0
    try:
        with pytest.raises(ConnectionError, match="reader stopped accepting bytes"):
            handler._send_body(memoryview(b"abcdefgh"))
        assert len(calls) == 1 + bool(accepted_before)
        assert handler._accepted == accepted_before
        assert list(handler._recent) == ([accepted_before] if accepted_before else [])
        assert handler._refusals == 0
        assert conn.gettimeout() == 2.0
        assert (handler._last_accept >= 0) == bool(accepted_before)
        if accepted_before:
            peer.settimeout(1.0)
            assert peer.recv(8) == b"abc"
    finally:
        conn.close()
        peer.close()


def test_zero_byte_send_releases_the_only_http_reader_slot(tmp_path, monkeypatch):
    import growing_http

    monkeypatch.setattr(growing_http, "MAX_READERS", 1)
    g = Growing(str(tmp_path / "zero-send.partial"), len(DATA), "id")
    g.append(DATA, 0, "id")
    srv = GrowingServer(wait=2.0, send_wait=300.0)
    real_send = socket.socket.send
    zero = threading.Event()

    def send(sock, data, *args):
        if (not zero.is_set() and not sock.getblocking()
                and sock.getsockname()[1] == srv.server_address[1]):
            zero.set()
            return 0
        return real_send(sock, data, *args)

    monkeypatch.setattr(socket.socket, "send", send)
    url = srv.add(g)
    srv.start()
    try:
        with _get(url) as response:
            with pytest.raises(http.client.IncompleteRead) as exc:
                response.read()
        assert zero.is_set() and exc.value.partial == b""
        assert srv.give_ups[-1]["body_accepted"] == 0
        assert srv.give_ups[-1]["recent_accepts"] == []
        assert "reader stopped accepting bytes" in srv.give_ups[-1]["reason"]
        deadline = time.monotonic() + 3.0
        while True:
            try:
                with _get(url, "bytes=0-9") as response:
                    assert response.read() == DATA[:10]
                break
            except (urllib.error.URLError, ConnectionError, http.client.HTTPException):
                assert time.monotonic() < deadline
                time.sleep(0.02)
    finally:
        srv.close()
