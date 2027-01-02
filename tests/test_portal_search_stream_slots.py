"""The house-search stream is throttled, capped and returns its slot on every exit (#5655)."""
from __future__ import annotations

import sys
import threading
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal


def _server():
    srv = portal._PortalHTTPServer.__new__(portal._PortalHTTPServer)
    srv._event_lock = threading.Lock()
    srv._search_streams = {}
    srv.stopping = threading.Event()
    srv.failures = portal.failure_boundary.Notifier()
    srv.session_participant = lambda token: "p1"
    for name in ("acquire_search_stream", "release_search_stream"):
        method = getattr(portal._PortalHTTPServer, name, None)
        if method is not None:
            setattr(srv, name, method.__get__(srv))
    srv.library_search_stream = lambda text, limit: iter([("results", {}), ("done", {})])
    return srv


class _Wfile:
    def __init__(self, fail=False):
        self.data, self.fail = b"", fail

    def write(self, b):
        if self.fail:
            raise BrokenPipeError()
        self.data += b

    def flush(self):
        pass


class _Stub:
    path = "/api/search/stream?q=abc"

    def __init__(self, srv, throttled=False, wfile=None):
        self.server, self.sent, self.throttled = srv, [], throttled
        self.wfile = wfile or _Wfile()
        self.throttle_calls = []

    def _authorized(self, *a, **k):
        return True

    def _throttle(self, cls):
        self.throttle_calls.append(cls)
        return self.throttled

    def _cookie_token(self):
        return "t"

    def _error(self, *a, **k):
        self.sent.append(a)

    def _send(self, *a, **k):
        self.sent.append(a)

    def send_response(self, *a):
        pass

    def send_header(self, *a):
        pass

    def end_headers(self):
        pass


def _run(stub):
    serve = getattr(portal._Handler, "_serve_search_stream", None)
    if serve is not None:
        stub._serve_search_stream = types.MethodType(serve, stub)
    for name in ("_send_sse_event", "_send_sse_failure"):
        setattr(stub, name, types.MethodType(getattr(portal._Handler, name), stub))
    return portal._Handler._search_stream(stub)


def test_stream_applies_the_read_throttle():
    stub = _Stub(_server(), throttled=True)
    _run(stub)
    assert stub.throttle_calls == ["read"]
    assert stub.wfile.data == b""


def test_per_participant_cap_refuses_with_429_and_takes_no_slot():
    srv = _server()
    srv._search_streams = {"p1": portal.SEARCH_STREAMS_PER_PARTICIPANT}
    stub = _Stub(srv)
    _run(stub)
    assert stub.sent[0][0] == 429
    assert srv._search_streams == {"p1": portal.SEARCH_STREAMS_PER_PARTICIPANT}


def test_total_cap_refuses():
    srv = _server()
    srv._search_streams = {f"g{i}": 1 for i in range(portal.SEARCH_STREAMS_TOTAL)}
    stub = _Stub(srv)
    _run(stub)
    assert stub.sent[0][0] == 429


def test_normal_end_holds_a_slot_while_streaming_then_returns_it():
    srv = _server()
    held = []

    def gen(text, limit):
        held.append(dict(srv._search_streams))
        yield "results", {}
        yield "done", {}
    srv.library_search_stream = gen
    stub = _Stub(srv)
    _run(stub)
    assert held == [{"p1": 1}]
    assert b"event: done" in stub.wfile.data
    assert srv._search_streams == {}


def test_client_disconnect_returns_slot_and_closes_generator():
    srv = _server()
    closed, held = [], []

    def gen(text, limit):
        held.append(dict(srv._search_streams))
        try:
            yield "results", {}
            yield "done", {}
        finally:
            closed.append(True)
    srv.library_search_stream = gen
    _run(_Stub(srv, wfile=_Wfile(fail=True)))
    assert srv._search_streams == {}
    assert closed == [True]
    assert held == [{"p1": 1}]


def test_generator_error_returns_slot(monkeypatch):
    srv = _server()
    logged = []
    monkeypatch.setattr(portal.error_log, "log", lambda message, **_kw: logged.append(message))

    held = []

    def gen(text, limit):
        held.append(dict(srv._search_streams))
        raise RuntimeError("boom")
        yield
    srv.library_search_stream = gen
    stub = _Stub(srv)
    _run(stub)
    assert b"event: error" in stub.wfile.data and b"boom" not in stub.wfile.data  # told in words (#10332)
    assert len(logged) == 1 and "boom" in logged[0]
    assert held == [{"p1": 1}]
    assert srv._search_streams == {}


def test_stopping_server_ends_stream_after_first_frame():
    srv = _server()
    srv.stopping.set()
    stub = _Stub(srv)
    _run(stub)
    assert b"event: results" in stub.wfile.data
    assert b"event: done" not in stub.wfile.data
    assert srv._search_streams == {}
