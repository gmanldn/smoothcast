"""A room event stream slot is returned exactly once on every exit path (#5557)."""
from __future__ import annotations

import sys
import threading
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal
from portal_errors import PortalRequestError


def _server():
    srv = portal._PortalHTTPServer.__new__(portal._PortalHTTPServer)
    srv._event_lock = threading.Lock()
    srv._event_streams = {}
    srv.session_participant = lambda token: "p1"
    srv.session_is_host = lambda token: False
    srv.room_events = SimpleNamespace(replay=lambda *a: ([], None), publish=lambda *a, **k: b"x")
    srv.stopping = threading.Event()
    srv.clock = lambda: 0.0
    srv.acquire_event_stream = portal._PortalHTTPServer.acquire_event_stream.__get__(srv)
    srv.release_event_stream = portal._PortalHTTPServer.release_event_stream.__get__(srv)
    return srv


class _Stub:
    headers: dict = {}

    def __init__(self, srv, **over):
        self.server = srv
        self.sent = []
        self.__dict__.update(over)

    def _authorized(self, *a, **k):
        return True

    def _cookie_token(self):
        return "t"

    def _status_version(self):
        return None

    def _event_key(self):
        return None

    def _room_payload(self, *a, **k):
        return {"state": {}}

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
    stub._serve_events = types.MethodType(portal._Handler._serve_events, stub)
    return portal._Handler._events(stub)


def test_payload_failure_other_than_request_error_returns_slot():
    srv = _server()

    def boom(*a, **k):
        raise RuntimeError("boom")
    with pytest.raises(RuntimeError):
        _run(_Stub(srv, _room_payload=boom))
    assert srv._event_streams == {}


def test_request_error_returns_slot_once():
    srv = _server()
    srv._event_streams = {"p1": 2, "p2": 1}

    def refuse(*a, **k):
        raise PortalRequestError(503, "not ready")
    stub = _Stub(srv, _room_payload=refuse)
    _run(stub)
    assert srv._event_streams == {"p1": 2, "p2": 1}
    assert stub.sent[0][0] == 503


def test_replay_failure_returns_slot():
    srv = _server()

    def boom(*a):
        raise ValueError("bad replay")
    srv.room_events = SimpleNamespace(replay=boom)
    with pytest.raises(ValueError):
        _run(_Stub(srv))
    assert srv._event_streams == {}


@pytest.mark.parametrize("stage", ["send_response", "end_headers"])
def test_disconnect_before_headers_flush_returns_slot(stage):
    srv = _server()

    def gone(*a):
        raise BrokenPipeError()
    with pytest.raises(BrokenPipeError):
        _run(_Stub(srv, **{stage: gone}))
    assert srv._event_streams == {}


def test_mid_loop_disconnect_releases_exactly_once():
    srv = _server()
    srv._event_streams = {"p1": 1}  # another live stream of the same guest

    class Wfile:
        def write(self, data):
            raise BrokenPipeError()

        def flush(self):
            pass
    _run(_Stub(srv, wfile=Wfile()))
    assert srv._event_streams == {"p1": 1}


def test_caps_still_refuse_and_a_refusal_takes_no_slot():
    srv = _server()
    srv._event_streams = {"p1": portal.EVENT_STREAMS_PER_PARTICIPANT}
    stub = _Stub(srv)
    _run(stub)
    assert stub.sent[0][0] == 429
    assert srv._event_streams == {"p1": portal.EVENT_STREAMS_PER_PARTICIPANT}
    srv._event_streams = {f"g{i}": 1 for i in range(portal.EVENT_STREAMS_TOTAL)}
    stub = _Stub(srv)
    _run(stub)
    assert stub.sent[0][0] == 429
    assert "p1" not in srv._event_streams


def test_release_never_goes_negative():
    srv = _server()
    srv.release_event_stream("p1")
    srv.release_event_stream("p1")
    assert srv._event_streams == {}
