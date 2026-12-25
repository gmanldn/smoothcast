import socketserver
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest

import task_runtime
from torznab_transport import LocalEndpoint

KEY = "x" * 32


@pytest.mark.parametrize("service,indexer,path", [
    ("jackett", "publisher-fixture", "/api/v2.0/indexers/publisher-fixture/results/torznab/api"),
    ("prowlarr", "7", "/7/api"),
])
def test_enrolled_route_and_query_encoding(service, indexer, path):
    endpoint = LocalEndpoint(service, indexer, 9117, KEY)
    params = {"t": "search", "q": "Open film & music", "limit": "50", "offset": "0"}
    target = urlsplit(endpoint._target(params))
    assert not target.netloc and target.path == path
    assert parse_qs(target.query) == {key: [value] for key, value in {**params, "apikey": KEY}.items()}
    assert KEY not in repr(endpoint)


@pytest.mark.parametrize("service,indexer,port,key", [
    ("jackett", "all", 9117, KEY), ("jackett", "../all", 9117, KEY),
    ("jackett", "a?x=1", 9117, KEY), ("prowlarr", "0", 9696, KEY),
    ("prowlarr", "01", 9696, KEY), ("other", "7", 9696, KEY),
    ("jackett", "test", True, KEY), ("jackett", "test", 80, KEY),
    ("jackett", "test", 9117, "bad\r\nkey"),
])
def test_invalid_enrollments_fail_closed(service, indexer, port, key):
    with pytest.raises(ValueError, match="Invalid local Torznab enrollment"):
        LocalEndpoint(service, indexer, port, key)


@pytest.mark.parametrize("params", [
    {"t": "download", "id": "1"}, {"t": "caps", "apikey": "override"},
    {"t": "search", "q": "Open film", "limit": "5000", "offset": "0"},
    {"t": "search", "q": "Open film", "limit": "50", "offset": "150"},
])
def test_unapproved_request_is_rejected_before_connect(params):
    endpoint = LocalEndpoint("jackett", "publisher-fixture", 9117, KEY)
    with pytest.raises(ValueError, match="Invalid Torznab request"):
        endpoint.fetch(params, 100, lambda: False, 10, clock=lambda: 0)


class Reply:
    def __init__(self, status, body, length=None):
        self.status, self.body, self.length = status, bytearray(body), length
        self.closed = False

    def close(self):
        self.closed = True

    def getheader(self, _):
        return self.length

    def read1(self, size):
        block = self.body[:size]
        del self.body[:size]
        return bytes(block)


class Connection:
    sock = None

    def __init__(self, response):
        self.response, self.requests, self.closed = response, [], False

    def connect(self):
        pass

    def request(self, method, target, headers):
        self.requests.append((method, target, headers))

    def getresponse(self):
        return self.response

    def close(self):
        self.closed = True


def call(reply, limit=100, cancelled=lambda: False):
    conn = Connection(reply)
    endpoint = LocalEndpoint("prowlarr", "7", 9696, KEY)

    def connect(host, port, timeout):
        assert (host, port, timeout) == ("127.0.0.1", 9696, 2.0)
        return conn

    try:
        data = endpoint.fetch({"t": "caps"}, limit, cancelled, 10, clock=lambda: 0, connection=connect)
        return data, conn
    finally:
        assert conn.closed
        assert reply.closed
        assert len(conn.requests) == 1


def test_successful_response_is_bounded_and_local():
    data, conn = call(Reply(200, b"<caps/>", "7"))
    assert data == b"<caps/>"
    assert conn.requests[0][0] == "GET"


@pytest.mark.parametrize("reply,limit", [
    (Reply(302, b"redirect"), 100), (Reply(401, b"denied"), 100),
    (Reply(200, b"large", "101"), 100), (Reply(200, b"large"), 4),
    (Reply(200, b"short", "9"), 100), (Reply(200, b"data", "invalid"), 100),
])
def test_invalid_response_fails_without_redirect_or_secret(reply, limit):
    with pytest.raises(OSError, match="^Local Torznab request failed$") as error:
        call(reply, limit)
    assert KEY not in str(error.value)


def test_revocation_after_request_discards_reply():
    checks = iter([False, False, True])
    with pytest.raises(OSError, match="^Local Torznab request failed$"):
        call(Reply(200, b"<caps/>"), cancelled=lambda: next(checks))


@pytest.mark.parametrize("phase", ["header", "chunk"])
def test_trickled_response_cannot_run_past_absolute_deadline(phase):
    complete = threading.Event()
    stop = threading.Event()

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            while self.rfile.readline().strip():
                pass
            try:
                if phase == "header":
                    self.wfile.write(b"HTTP/1.1 200 OK\r\nX-Drip: ")
                else:
                    self.wfile.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n")
                # Each individual socket read is well within its idle timeout.
                for _ in range(32):
                    if stop.wait(.05):
                        return
                    self.wfile.write(b"x" if phase == "header" else b"0")
                    self.wfile.flush()
                complete.set()
                self.wfile.write(b"\r\nContent-Length: 0\r\n\r\n" if phase == "header" else b"\r\n\r\n")
            except OSError:
                pass

    with socketserver.TCPServer(("127.0.0.1", 0), Handler) as server:
        server.timeout = 3
        worker = threading.Thread(target=server.handle_request, daemon=True)
        worker.start()
        try:
            endpoint = LocalEndpoint("jackett", "fixture", server.server_address[1], KEY)
            with pytest.raises(OSError, match="^Local Torznab request failed$"):
                endpoint.fetch({"t": "caps"}, 1024, lambda: False, time.monotonic() + .30)
            assert not complete.is_set(), "deadline must interrupt a slow-drip protocol read"
        finally:
            stop.set()
            worker.join(timeout=4)
        assert not worker.is_alive()


@pytest.mark.parametrize("phase", ["header", "chunk"])
def test_revocation_interrupts_buffered_protocol_reads(phase):
    revoked = threading.Event()
    complete = threading.Event()
    stop = threading.Event()

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            while self.rfile.readline().strip():
                pass
            try:
                if phase == "header":
                    self.wfile.write(b"HTTP/1.1 200 OK\r\nX-Drip: ")
                else:
                    self.wfile.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n")
                for index in range(32):
                    if stop.wait(.05):
                        return
                    self.wfile.write(b"x" if phase == "header" else b"0")
                    self.wfile.flush()
                    if index == 2:
                        revoked.set()
                complete.set()
                self.wfile.write(b"\r\nContent-Length: 0\r\n\r\n" if phase == "header" else b"\r\n\r\n")
            except OSError:
                pass

    with socketserver.TCPServer(("127.0.0.1", 0), Handler) as server:
        server.timeout = 3
        worker = threading.Thread(target=server.handle_request, daemon=True)
        worker.start()
        try:
            endpoint = LocalEndpoint("jackett", "fixture", server.server_address[1], KEY)
            with pytest.raises(OSError, match="^Local Torznab request failed$"):
                endpoint.fetch({"t": "caps"}, 1024, revoked.is_set, time.monotonic() + 4)
            assert revoked.is_set()
            assert not complete.is_set(), "revocation must interrupt a buffered protocol read"
        finally:
            stop.set()
            worker.join(timeout=4)
        assert not worker.is_alive()


@pytest.mark.parametrize("closed_before", [True, False])
def test_read_guard_is_owned_by_the_task_runtime(monkeypatch, closed_before):
    runtime = task_runtime.Runtime()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    interrupted = threading.Event()

    class Wire:
        def settimeout(self, _):
            pass

        def shutdown(self, _):
            interrupted.set()

    class Guarded(Connection):
        sock = Wire()

        def getresponse(self):
            assert runtime.daemon_count == 1
            runtime.shutdown(0)
            assert interrupted.wait(2), "runtime shutdown must interrupt the read"
            raise OSError("interrupted")

    conn = Guarded(Reply(200, b""))
    if closed_before:
        runtime.shutdown(0)
    with pytest.raises(OSError, match="^Local Torznab request failed$"):
        LocalEndpoint("prowlarr", "7", 9696, KEY).fetch(
            {"t": "caps"}, 100, lambda: False, time.monotonic() + 30,
            connection=lambda *a, **k: conn)
    assert conn.closed
    assert bool(conn.requests) is not closed_before
    assert runtime.daemon_count == 0


@pytest.mark.parametrize("status,header,wait", [(429, "600", 600), (503, "soon", 0), (500, "600", 0)])
def test_only_a_numeric_retry_after_on_429_or_503_is_kept(status, header, wait):
    with pytest.raises(OSError) as error:
        call(Reply(status, b"", header))
    assert error.value.retry_after == wait
