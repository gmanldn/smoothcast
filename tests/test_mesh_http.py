"""Bounded mesh RPC workers and generation fencing, loopback only (#696)."""
from concurrent.futures import Future
import http.client
from http.server import ThreadingHTTPServer
from pathlib import Path
import socket
import sys
import threading
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import mesh_http
import task_runtime


class QueuedLoop:
    def __init__(self):
        self.callbacks = []

    def call_soon_threadsafe(self, callback):
        self.callbacks.append(callback)

    def call_soon_urgent(self, callback):
        self.call_soon_threadsafe(callback)
        return True

    def call_soon_completion(self, callback):
        self.callbacks.append(callback)
        return True

    def drain(self):
        while self.callbacks:
            self.callbacks.pop(0)()


class HeldRuntime:
    def __init__(self, delegate):
        self.delegate = delegate
        self.tasks = {"network": [], "network_probe": []}

    def scope(self, **kwargs):
        return self.delegate.scope(**kwargs)

    def spawn_daemon(self, *args, **kwargs):
        return self.delegate.spawn_daemon(*args, **kwargs)

    def submit(self, work_class, scope, work):
        future = Future()
        self.tasks[work_class].append((lambda: work(scope), future, scope))
        return future

@pytest.fixture
def rpc(monkeypatch):
    runtime = HeldRuntime(task_runtime.shared())
    monkeypatch.setattr(mesh_http.task_runtime, "shared", lambda: runtime)
    loop = QueuedLoop()
    transport = mesh_http.HttpRpc(loop, "127.0.0.1")
    try:
        yield transport, loop
    finally:
        transport.close()


def test_outbound_queue_is_bounded_and_releases_completed_capacity(rpc):
    transport, loop = rpc
    results = []
    def callback(reply, error):
        results.append((reply, error))

    for _ in range(mesh_http.MAX_CLIENT_PENDING + 1):
        transport.request("127.0.0.1:8888", b"x", callback)
    assert len(transport._runtime.tasks["network"]) == mesh_http.MAX_CLIENT_PENDING
    assert not hasattr(transport, "_pool") and not hasattr(transport, "_probe_pool")
    loop.drain()
    assert results == [(None, "busy")]
    _work, future, scope = transport._runtime.tasks["network"][0]
    future.set_result((b"ok", None))
    assert scope.cancelled and future not in transport._client_scopes
    loop.drain()
    assert results[-1] == (b"ok", None)
    transport.request("127.0.0.1:8888", b"x", callback)
    assert len(transport._runtime.tasks["network"]) == mesh_http.MAX_CLIENT_PENDING + 1


def test_close_fences_already_queued_rpc_completions(rpc):
    transport, loop = rpc
    results = []
    transport.request("127.0.0.1:8888", b"x", lambda *args: results.append(args))
    transport._runtime.tasks["network"][0][1].set_result((b"ok", None))
    assert loop.callbacks
    transport.close()
    loop.drain()
    assert results == []


def test_server_loop_is_owned_and_cancelled_on_close(rpc):
    transport, _loop = rpc
    thread = transport._thread
    scope = transport._server_scope
    assert thread is not None and thread.is_alive()
    assert not scope.cancelled
    transport.close()
    assert scope.cancelled
    assert not thread.is_alive()


def test_inbound_timed_out_callback_cannot_mutate_mesh(rpc, monkeypatch):
    transport, loop = rpc
    calls = []
    transport.set_handler(lambda *args: calls.append(args))
    monkeypatch.setattr(mesh_http, "SERVE_TIMEOUT_S", 0)
    assert transport._call("127.0.0.1", b"x") is None
    loop.drain()
    assert calls == []


def test_expired_queued_request_never_opens_socket(rpc, monkeypatch):
    transport, _ = rpc
    transport.request("127.0.0.1:8888", b"x", lambda *_: None, timeout=0)
    work, _future, _scope = transport._runtime.tasks["network"][0]
    monkeypatch.setattr(mesh_http.http.client, "HTTPConnection",
                        lambda *_a, **_k: pytest.fail("expired request opened socket"))
    assert work() == (None, "timeout")


def test_connection_admission_happens_before_worker_creation(monkeypatch):
    admitted, rejected = [], []
    monkeypatch.setattr(ThreadingHTTPServer, "process_request",
                        lambda self, request, address: admitted.append(request))
    monkeypatch.setattr(ThreadingHTTPServer, "process_request_thread",
                        lambda self, request, address: None)
    server = mesh_http._Server(("127.0.0.1", 0), mesh_http.BaseHTTPRequestHandler)
    monkeypatch.setattr(server, "_reject_busy", rejected.append)
    try:
        for n in range(mesh_http.MAX_CONCURRENT + 1):
            server.process_request(n, None)
        assert len(admitted) == mesh_http.MAX_CONCURRENT
        assert rejected == [mesh_http.MAX_CONCURRENT]
        server.process_request_thread(admitted[0], None)
        server.process_request("new", None)
        assert admitted[-1] == "new"
    finally:
        server.server_close()


def test_one_source_cannot_hold_every_connection_slot(monkeypatch):
    """A single LAN source must never occupy the whole admission pool (#4008)."""
    admitted, rejected = [], []
    monkeypatch.setattr(ThreadingHTTPServer, "process_request",
                        lambda self, request, address: admitted.append((request, address)))
    monkeypatch.setattr(ThreadingHTTPServer, "process_request_thread",
                        lambda self, request, address: None)
    server = mesh_http._Server(("127.0.0.1", 0), mesh_http.BaseHTTPRequestHandler)
    monkeypatch.setattr(server, "_reject_busy", rejected.append)
    cap = mesh_http.MAX_CONCURRENT // 2
    slow, other = ("10.0.0.9", 41000), ("10.0.0.10", 41001)
    try:
        # One address, many ephemeral ports, still only half of the slots.
        for n in range(cap + 1):
            server.process_request(n, slow)
        assert len(admitted) == cap and len(rejected) == 1
        # Another source is admitted while the greedy one is saturated.
        server.process_request("other", other)
        assert admitted[-1] == ("other", other) and len(rejected) == 1
        # Releasing one of its connections frees exactly its share again.
        server.process_request_thread(admitted[0][0], slow)
        server.process_request("retry", slow)
        assert admitted[-1] == ("retry", slow) and len(rejected) == 1
    finally:
        server.server_close()


def test_connection_slot_cap_is_released_when_connections_close(monkeypatch):
    """A saturated source's share is released with its connections (#4008)."""
    admitted, rejected = [], []
    monkeypatch.setattr(ThreadingHTTPServer, "process_request",
                        lambda self, request, address: admitted.append((request, address)))
    monkeypatch.setattr(ThreadingHTTPServer, "process_request_thread",
                        lambda self, request, address: None)
    server = mesh_http._Server(("127.0.0.1", 0), mesh_http.BaseHTTPRequestHandler)
    monkeypatch.setattr(server, "_reject_busy", rejected.append)
    cap = mesh_http.MAX_CONCURRENT // 2
    source = ("10.0.0.9", 41000)
    try:
        for n in range(cap):
            server.process_request(n, source)
        assert server._source_open["10.0.0.9"] == cap
        for request, address in list(admitted):
            server.process_request_thread(request, address)
        # Every charge returns: no residue, so the address holds a full share again.
        assert server._source_open == {}
        for n in range(cap):
            server.process_request(n, source)
        assert len(admitted) == 2 * cap and not rejected
    finally:
        server.server_close()


def test_connection_overload_returns_bounded_retryable_http_response():
    server = mesh_http._Server(("127.0.0.1", 0), mesh_http.BaseHTTPRequestHandler)
    client, request = socket.socketpair()
    server._connection_slots = threading.BoundedSemaphore(0)
    try:
        server.process_request(request, None)
        response = client.recv(512)
        assert response.startswith(b"HTTP/1.1 503 Service Unavailable\r\n")
        assert b"Retry-After: 1\r\n" in response
        assert b"Content-Length: 0\r\n" in response
        assert client.recv(1) == b""
    finally:
        client.close()
        server.server_close()


def test_inbound_overload_notifies_before_dispatch_and_allows_retry(rpc, monkeypatch):
    transport, loop = rpc
    received = []
    transport.set_handler(lambda _source, payload: received.append(payload) or b"ok")
    transport._inbound_slots = threading.BoundedSemaphore(0)

    def post(payload):
        connection = http.client.HTTPConnection("127.0.0.1", transport.port, timeout=2)
        try:
            connection.request("POST", mesh_http.PATH, body=payload)
            response = connection.getresponse()
            return response.status, response.getheader("Retry-After"), response.read()
        finally:
            connection.close()

    assert post(b"mutate\n{}") == (503, str(mesh_http.BUSY_RETRY_AFTER_S), b"")
    assert received == []  # A retryable response means this attempt was not dispatched.

    transport._inbound_slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(loop, "call_soon_threadsafe", lambda callback: callback())
    assert post(b"mutate\n{}") == (200, None, b"ok")
    assert received == [b"mutate\n{}"]


def test_membership_probes_have_reserved_capacity_under_replication_load(rpc):
    transport, loop = rpc
    results = []
    def callback(*args):
        results.append(args)

    for _ in range(mesh_http.MAX_CLIENT_PENDING):
        transport.request("127.0.0.1:8888", b'acquisition_job\n{}', callback)
    transport.request("127.0.0.1:8888", b'push\n{}', callback)
    transport.request("127.0.0.1:8888", b'ping\n{}', callback)
    transport.request("127.0.0.1:8888", b'pingreq\n{}', callback)
    assert len(transport._runtime.tasks["network"]) == mesh_http.MAX_CLIENT_PENDING
    assert len(transport._runtime.tasks["network_probe"]) == 2
    loop.drain()
    assert results == [(None, "busy")]
    transport._runtime.tasks["network_probe"][0][1].set_result((b'{}', None))
    loop.drain()
    assert results[-1] == (b'{}', None)


def test_probe_queue_is_bounded_and_cannot_starve_regular_requests(rpc):
    transport, loop = rpc
    results = []
    def callback(*args):
        results.append(args)

    for _ in range(mesh_http.MAX_PROBE_PENDING + 1):
        transport.request("127.0.0.1:8888", b'ping\n{}', callback)
    # An unknown kind beginning with "ping" is not a membership probe.
    transport.request("127.0.0.1:8888", b'pingother\n{}', callback)
    assert len(transport._runtime.tasks["network_probe"]) == mesh_http.MAX_PROBE_PENDING
    assert len(transport._runtime.tasks["network"]) == 1
    loop.drain()
    assert results == [(None, "busy")]
    transport._runtime.tasks["network_probe"][0][1].set_result((None, "timeout"))
    transport.request("127.0.0.1:8888", b'pingreq\n{}', callback)
    assert len(transport._runtime.tasks["network_probe"]) == mesh_http.MAX_PROBE_PENDING
    loop.drain()
    assert results[-2:] == [(None, "timeout"), (None, "busy")]
    transport.request("127.0.0.1:8888", b'pingreq\n{}', callback)
    assert len(transport._runtime.tasks["network_probe"]) == mesh_http.MAX_PROBE_PENDING + 1


def test_close_cancels_pending_probe_work_and_fences_its_callbacks(rpc):
    transport, loop = rpc
    results = []
    for _ in range(2):
        transport.request("127.0.0.1:8888", b'ping\n{}',
                          lambda *args: results.append(args))
    first, second = (future for _, future, _scope in transport._runtime.tasks["network_probe"])
    second_scope = transport._runtime.tasks["network_probe"][1][2]
    first.set_result((b'{}', None))
    assert loop.callbacks
    transport.close()
    assert second.cancelled()
    assert second_scope.cancelled
    loop.drain()
    assert results == []


def _lift_peer_caps(monkeypatch):
    monkeypatch.setattr(mesh_http, "MAX_INBOUND_PER_PEER", mesh_http.MAX_INBOUND_PENDING)
    monkeypatch.setattr(mesh_http, "MAX_INBOUND_PROBE_PER_PEER", mesh_http.MAX_INBOUND_PROBE_PENDING)


def test_one_peer_cannot_take_every_inbound_slot_and_slots_return(rpc, monkeypatch):
    transport, loop = rpc
    transport.set_handler(lambda *_a: b"ok")
    monkeypatch.setattr(mesh_http, "SERVE_TIMEOUT_S", 0)
    for lane, cap in ((b"acquisition_job\n{}", mesh_http.MAX_INBOUND_PER_PEER),
                      (b"ping\n{}", mesh_http.MAX_INBOUND_PROBE_PER_PEER)):
        for _ in range(cap):
            assert transport._call("10.0.0.7", lane) is None
        with pytest.raises(mesh_http._InboundBusy):
            transport._call("10.0.0.7", lane)
        # Another peer still gets admission in the same lane.
        assert transport._call("10.0.0.8", lane) is None
    loop.drain()
    assert transport._peer_pending == {}
    assert transport._call("10.0.0.7", b"sync\n{}") is None
    loop.drain()
    assert transport._peer_pending == {}


def test_timed_out_inbound_callbacks_retain_bounded_admission(rpc, monkeypatch):
    _lift_peer_caps(monkeypatch)  # this test exercises the global lane bound
    transport, loop = rpc
    calls = []
    transport.set_handler(lambda *args: calls.append(args))
    monkeypatch.setattr(mesh_http, "SERVE_TIMEOUT_S", 0)
    for _ in range(mesh_http.MAX_INBOUND_PENDING):
        assert transport._call("127.0.0.1", b"x") is None
    for _ in range(100):
        with pytest.raises(mesh_http._InboundBusy):
            transport._call("127.0.0.1", b"x")
    assert len(loop.callbacks) == mesh_http.MAX_INBOUND_PENDING
    loop.drain()
    assert calls == []
    assert transport._call("127.0.0.1", b"x") is None
    assert len(loop.callbacks) == 1
    loop.drain()


def test_inbound_submission_failure_returns_slot(rpc, monkeypatch):
    transport, loop = rpc
    def fail(_callback):
        raise RuntimeError("loop unavailable")

    monkeypatch.setattr(loop, "call_soon_threadsafe", fail)
    for _ in range(mesh_http.MAX_INBOUND_PENDING + 1):
        with pytest.raises(RuntimeError, match="loop unavailable"):
            transport._call("127.0.0.1", b"x")
    assert not loop.callbacks


def test_inbound_probe_admission_survives_full_regular_backlog(rpc, monkeypatch):
    _lift_peer_caps(monkeypatch)  # this test exercises the global lane bound
    transport, loop = rpc
    calls = []

    def handler(source, payload):
        calls.append((source, payload))
        return b"{}"

    transport.set_handler(handler)
    with monkeypatch.context() as patch:
        patch.setattr(mesh_http, "SERVE_TIMEOUT_S", 0)
        for _ in range(mesh_http.MAX_INBOUND_PENDING):
            assert transport._call("127.0.0.1", b"acquisition_job\n{}") is None
        with pytest.raises(mesh_http._InboundBusy):
            transport._call("127.0.0.1", b"pingother\n{}")
    # Allow the next submitted callback to execute, without freeing any of
    # the regular backlog. This tests admission, not event-loop priority.
    monkeypatch.setattr(loop, "call_soon_threadsafe", lambda run: run())
    for payload in (b"ping\n{}", b"pingreq\n{}"):
        assert transport._call("127.0.0.1", payload) == b"{}"
    assert len(loop.callbacks) == mesh_http.MAX_INBOUND_PENDING
    assert calls == [("127.0.0.1", b"ping\n{}"), ("127.0.0.1", b"pingreq\n{}")]
    loop.drain()
    assert len(calls) == 2


def test_inbound_probe_timeout_backlog_is_independently_bounded(rpc, monkeypatch):
    _lift_peer_caps(monkeypatch)  # this test exercises the global lane bound
    transport, loop = rpc
    monkeypatch.setattr(mesh_http, "SERVE_TIMEOUT_S", 0)
    for _ in range(mesh_http.MAX_INBOUND_PROBE_PENDING):
        assert transport._call("127.0.0.1", b"ping\n{}") is None
    for _ in range(100):
        with pytest.raises(mesh_http._InboundBusy):
            transport._call("127.0.0.1", b"pingreq\n{}")
    for _ in range(mesh_http.MAX_INBOUND_PENDING):
        assert transport._call("127.0.0.1", b"acquisition_job\n{}") is None
    assert len(loop.callbacks) == (mesh_http.MAX_INBOUND_PENDING
                                   + mesh_http.MAX_INBOUND_PROBE_PENDING)
    loop.drain()
    assert transport._call("127.0.0.1", b"ping\n{}") is None
    loop.drain()



def test_urgent_loop_rejection_releases_probe_slot(rpc, monkeypatch):
    transport, loop = rpc
    monkeypatch.setattr(loop, "call_soon_urgent", lambda _run: False)
    for _ in range(2 * mesh_http.MAX_INBOUND_PROBE_PENDING):
        with pytest.raises(mesh_http._InboundBusy):
            transport._call("127.0.0.1", b"ping\n{}")
    monkeypatch.setattr(loop, "call_soon_urgent", lambda run: (run(), True)[1])
    transport.set_handler(lambda _source, _payload: b"{}")
    assert transport._call("127.0.0.1", b"ping\n{}") == b"{}"



def test_completed_probe_uses_urgent_lane_before_normal_results(rpc, monkeypatch):
    transport, loop = rpc
    seen, urgent = [], []
    monkeypatch.setattr(loop, "call_soon_urgent", lambda run: (urgent.append(run), True)[1])
    transport.request("127.0.0.1:8888", b"sync\n{}", lambda *_: seen.append("normal"))
    transport.request("127.0.0.1:8888", b"ping\n{}", lambda *_: seen.append("probe"))
    transport._runtime.tasks["network"][0][1].set_result((b"{}", None))
    transport._runtime.tasks["network_probe"][0][1].set_result((b"{}", None))
    assert len(urgent) == len(loop.callbacks) == 1
    urgent.pop()()
    loop.drain()
    assert seen == ["probe", "normal"]


def test_probe_completion_falls_back_without_losing_reply(rpc, monkeypatch):
    transport, loop = rpc
    seen = []
    monkeypatch.setattr(loop, "call_soon_urgent", lambda _run: False)
    transport.request("127.0.0.1:8888", b"ping\n{}", lambda *args: seen.append(args))
    transport._runtime.tasks["network_probe"][0][1].set_result((b"ok", None))
    assert len(loop.callbacks) == 1
    loop.drain()
    assert seen == [(b"ok", None)]


def test_completed_ordinary_calls_hold_admission_until_delivery(rpc):
    transport, loop = rpc
    seen = []
    for _ in range(mesh_http.MAX_CLIENT_PENDING):
        transport.request("127.0.0.1:8888", b"acquisition_job\n{}", lambda *args: seen.append(args))
    for _work, future, _scope in transport._runtime.tasks["network"]:
        future.set_result((b"ok", None))
    transport.request("127.0.0.1:8888", b"acquisition_job\n{}", lambda *args: seen.append(args))
    assert len(transport._runtime.tasks["network"]) == mesh_http.MAX_CLIENT_PENDING
    loop.drain()
    assert seen.count((b"ok", None)) == mesh_http.MAX_CLIENT_PENDING
    assert seen[-1] == (None, "busy")
    transport.request("127.0.0.1:8888", b"acquisition_job\n{}", lambda *args: seen.append(args))
    assert len(transport._runtime.tasks["network"]) == mesh_http.MAX_CLIENT_PENDING + 1


def test_queue_delay_is_attributed_to_the_urgent_and_routine_lanes(rpc, monkeypatch):
    from types import SimpleNamespace
    transport, loop = rpc
    now = [100.0]
    monkeypatch.setattr(mesh_http, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(mesh_http, "SERVE_TIMEOUT_S", 0)
    transport.set_handler(lambda *args: b"{}")
    assert transport._call("127.0.0.1", b"sync\n{}") is None   # queued behind the loop
    assert transport._call("127.0.0.1", b"ping\n{}") is None
    now[0] += 0.3
    loop.drain()
    delay = transport.queue_delay.snapshot()
    assert delay["routine"]["max_ms"] == pytest.approx(300.0)
    assert delay["urgent"]["max_ms"] == pytest.approx(300.0)
    assert transport.queue_delay.slow == 2
    now[0] += 5
    assert transport._call("127.0.0.1", b"ping\n{}") is None
    loop.drain()
    assert transport.queue_delay.snapshot()["urgent"]["count"] == 2   # waited 0: still counted


def test_outbound_queue_delay_is_attributed_to_the_client_and_probe_lanes(rpc, monkeypatch):
    from types import SimpleNamespace
    transport, _loop = rpc
    now = [50.0]
    monkeypatch.setattr(mesh_http, "time", SimpleNamespace(monotonic=lambda: now[0]))
    transport.request("127.0.0.1:1", b"sync\n{}", lambda *a: None)     # replication: client lane
    transport.request("127.0.0.1:1", b"ping\n{}", lambda *a: None)     # membership probe lane
    now[0] += 0.4
    for lane in ("network", "network_probe"):
        work, _future, _scope = transport._runtime.tasks[lane][0]
        work()                                                         # the worker finally picks it up
        now[0] += 0.0
    delay = transport.queue_delay.snapshot()
    assert delay["client"]["max_ms"] == pytest.approx(400.0)
    assert delay["client_probe"]["max_ms"] == pytest.approx(400.0)
    assert "urgent" not in delay and "routine" not in delay            # inbound lanes are separate


def _raw_post(port, content_length, body=b"abcd", *, recv_timeout=6.0):
    with socket.create_connection(("127.0.0.1", port), timeout=recv_timeout) as sock:
        sock.sendall(f"POST {mesh_http.PATH} HTTP/1.1\r\nContent-Length: {content_length}\r\n\r\n"
                     .encode() + body)
        try:
            return sock.recv(512)
        except OSError:
            return b""


@pytest.mark.parametrize("value", ["+4", "1_0", "-1", "4.0", "0x4", "", " ", "4 4"])
def test_non_canonical_content_length_is_rejected_before_dispatch(rpc, value):
    transport, loop = rpc
    seen = []
    transport.set_handler(lambda source, payload: seen.append(payload) or b"ok")
    response = _raw_post(transport.port, value)
    assert response.startswith(b"HTTP/1.1 400 ")
    assert seen == [] and loop.callbacks == []


@pytest.mark.parametrize("length", [mesh_http.MAX_RPC_BYTES + 1, "9" * 5000],
                         ids=["over-limit", "oversized-decimal"])
def test_oversized_content_length_is_413_without_reading_body(rpc, length):
    transport, loop = rpc
    response = _raw_post(transport.port, length)
    assert response.startswith(b"HTTP/1.1 413 ")
    assert loop.callbacks == []


def test_truncated_body_is_400_without_dispatch(rpc):
    transport, loop = rpc
    with socket.create_connection(("127.0.0.1", transport.port), timeout=8) as sock:
        sock.sendall(f"POST {mesh_http.PATH} HTTP/1.1\r\nContent-Length: 10\r\n\r\nabcd".encode())
        sock.shutdown(socket.SHUT_WR)  # peer closes mid-body
        assert sock.recv(512).startswith(b"HTTP/1.1 400 ")
    assert loop.callbacks == []


@pytest.mark.parametrize("length", ["4", "0" * 5000 + "4"], ids=["plain", "zero-padded"])
def test_body_read_error_closes_quietly_instead_of_raising(rpc, length):
    transport, loop = rpc
    handler_cls = transport._server.RequestHandlerClass
    handler = handler_cls.__new__(handler_cls)
    handler.client_address = ("127.0.0.1", 1)
    handler.path = mesh_http.PATH
    handler.headers = {"Content-Length": length}

    class Boom:
        def read1(self, _n):
            raise TimeoutError("slow sender")

    class Conn:
        def settimeout(self, _t):
            pass

    handler.rfile = Boom()
    handler.connection = Conn()
    handler.close_connection = False
    handler.do_POST()
    assert handler.close_connection is True and loop.callbacks == []


def test_peer_vanishing_mid_exchange_logs_no_traceback(rpc, capsys):
    transport, _ = rpc
    for exc in (BrokenPipeError(), ConnectionResetError(), TimeoutError()):
        try:
            raise exc
        except OSError:
            transport._server.handle_error(None, ("127.0.0.1", 1))
    assert capsys.readouterr().err == ""
    try:
        raise RuntimeError("real bug")
    except RuntimeError:
        transport._server.handle_error(None, ("127.0.0.1", 1))
    assert "real bug" in capsys.readouterr().err        # genuine defects stay visible


@pytest.mark.parametrize("address", ["127.0.0.1:²", "127.0.0.1:0", "127.0.0.1:65536",
                                     "127.0.0.1:99999999999",
                                     pytest.param("127.0.0.1:" + "9" * 5000, id="oversized-decimal"),
                                     "127.0.0.1:", "127.0.0.1"])
def test_malformed_or_out_of_range_peer_port_is_unreachable_without_a_worker(rpc, address):
    transport, loop = rpc
    results = []
    transport.request(address, b"ping\n{}", lambda r, e: results.append((r, e)))
    loop.drain()
    assert results == [(None, "unreachable")]
    assert transport._runtime.tasks == {"network": [], "network_probe": []}


def test_zero_padded_port_remains_eligible_for_worker_admission(rpc):
    transport, loop = rpc
    results = []
    transport.request("127.0.0.1:" + "0" * 5000 + "8888", b"x",
                      lambda r, e: results.append((r, e)))
    assert len(transport._runtime.tasks["network"]) == 1
    loop.drain()
    assert results == []


def test_slow_callback_does_not_leak_outbound_admission(rpc):
    transport, loop = rpc
    seen = []

    def explode(reply, error):
        seen.append(error)
        raise RuntimeError("callback bug")

    for _ in range(mesh_http.MAX_CLIENT_PENDING + 2):
        transport.request("999.1.1.1:1", b"x\n{}", explode)
    with pytest.raises(RuntimeError):
        loop.drain()
    assert seen and set(seen) == {"unreachable"}


def test_routine_timer_refusal_returns_busy_and_releases_every_admission(rpc, monkeypatch):
    transport, loop = rpc
    calls = []
    transport.set_handler(lambda *args: calls.append(args) or b"ok")
    monkeypatch.setattr(loop, "call_soon_threadsafe", lambda run: False)
    for _ in range(3 * mesh_http.MAX_INBOUND_PENDING):
        with pytest.raises(mesh_http._InboundBusy):
            transport._call("127.0.0.1", b"sync\n{}")
    assert not calls and not transport._peer_pending
    monkeypatch.setattr(loop, "call_soon_threadsafe", lambda run: (run(), True)[1])
    assert transport._call("127.0.0.1", b"sync\n{}") == b"ok"
    assert len(calls) == 1 and not transport._peer_pending


def test_charged_rpc_receipts_survive_both_full_timer_and_urgent_lanes(rpc, monkeypatch):
    transport, loop = rpc
    seen = []
    monkeypatch.setattr(loop, "call_soon_threadsafe", lambda run: False)
    monkeypatch.setattr(loop, "call_soon_urgent", lambda run: False)
    for lane, payload, count in (("network", b"acquisition_job\n{}", mesh_http.MAX_CLIENT_PENDING),
                                 ("network_probe", b"ping\n{}", mesh_http.MAX_PROBE_PENDING)):
        for _ in range(count):
            transport.request("127.0.0.1:8888", payload, lambda *args: seen.append(args))
        for _, future, _ in transport._runtime.tasks[lane]:
            future.set_result((b"ok", None))
    assert len(loop.callbacks) == mesh_http.MAX_CLIENT_PENDING + mesh_http.MAX_PROBE_PENDING
    assert not seen
    loop.drain()
    assert seen == [(b"ok", None)] * (mesh_http.MAX_CLIENT_PENDING + mesh_http.MAX_PROBE_PENDING)
    assert transport.completion_refused == 0
    transport.request("127.0.0.1:8888", b"sync\n{}", lambda *a: None)
    assert len(transport._runtime.tasks["network"]) == mesh_http.MAX_CLIENT_PENDING + 1


def test_completion_refusal_retires_charge_without_worker_callback(rpc, monkeypatch):
    transport, loop = rpc
    seen = []
    monkeypatch.setattr(loop, "call_soon_threadsafe", lambda run: False)
    monkeypatch.setattr(loop, "call_soon_completion", lambda run: False)
    for i in range(mesh_http.MAX_CLIENT_PENDING * 2):
        transport.request("127.0.0.1:8888", b"sync\n{}", lambda *args: seen.append(args))
        transport._runtime.tasks["network"][i][1].set_result((b"ok", None))
    assert not seen and not loop.callbacks
    assert transport.completion_refused == mesh_http.MAX_CLIENT_PENDING * 2


@pytest.mark.parametrize("lane,payload", [
    ("network", b"sync\n{}"), ("network_probe", b"ping\n{}"),
])
def test_charged_receipts_bypass_admissible_routine_backlog(rpc, monkeypatch, lane, payload):
    transport, loop = rpc
    seen, completed = [], []
    routine = [lambda: seen.append("routine")]
    monkeypatch.setattr(loop, "call_soon_threadsafe", lambda run: (routine.append(run), True)[1])
    monkeypatch.setattr(loop, "call_soon_urgent", lambda run: False)
    monkeypatch.setattr(loop, "call_soon_completion", lambda run: (completed.append(run), True)[1])
    transport.request("127.0.0.1:8888", payload, lambda *args: seen.append(args))
    transport._runtime.tasks[lane][0][1].set_result((b"ok", None))
    # Ordinary admission remains open, yet the charged result must bypass it.
    assert len(routine) == len(completed) == 1
    assert seen == []
    completed.pop()()
    assert seen == [(b"ok", None)]
    routine.pop()()
    assert seen == [(b"ok", None), "routine"]


def test_charged_receipt_uses_routine_fallback_when_completion_refused(rpc, monkeypatch):
    transport, loop = rpc
    seen = []
    monkeypatch.setattr(loop, "call_soon_completion", lambda run: False)
    transport.request("127.0.0.1:8888", b"sync\n{}", lambda *args: seen.append(args))
    transport._runtime.tasks["network"][0][1].set_result((b"ok", None))
    assert len(loop.callbacks) == 1 and not seen
    loop.drain()
    assert seen == [(b"ok", None)] and transport.completion_refused == 0


def test_uncharged_notices_do_not_consume_reserved_receipt_capacity(rpc, monkeypatch):
    transport, loop = rpc
    seen = []
    monkeypatch.setattr(loop, "call_soon_completion",
                        lambda run: pytest.fail("uncharged notice used a reserved slot"))
    transport.request("127.0.0.1:0", b"sync\n{}", lambda *args: seen.append(args))
    assert len(loop.callbacks) == 1
    loop.drain()
    assert seen == [(None, "unreachable")]


def test_unadmitted_busy_notices_use_only_spare_completion_headroom(rpc, monkeypatch):
    transport, loop = rpc
    seen = []
    capacity = mesh_http.MAX_COMPLETION_PENDING
    spare = capacity - mesh_http.MAX_CLIENT_PENDING - mesh_http.MAX_PROBE_PENDING
    monkeypatch.setattr(loop, "call_soon_threadsafe", lambda run: False)
    monkeypatch.setattr(loop, "call_soon_urgent", lambda run: False)

    def complete(run):
        if len(loop.callbacks) >= capacity:
            return False
        loop.callbacks.append(run)
        return True

    monkeypatch.setattr(loop, "call_soon_completion", complete)
    for lane, payload, count in (("network", b"acquisition_job\n{}", mesh_http.MAX_CLIENT_PENDING),
                                 ("network_probe", b"ping\n{}", mesh_http.MAX_PROBE_PENDING)):
        for _ in range(count):
            transport.request("127.0.0.1:8888", payload, lambda *args: seen.append(args))
        assert len(transport._runtime.tasks[lane]) == count

    # Saturate notice admission *before* the charged receipts complete.
    for _ in range(spare + 5):
        transport.request("127.0.0.1:8888", b"sync\n{}", lambda *args: seen.append(args))
    assert len(loop.callbacks) == spare
    assert transport.completion_refused == 5
    assert len(transport._runtime.tasks["network"]) == mesh_http.MAX_CLIENT_PENDING
    for tasks in transport._runtime.tasks.values():
        for _, future, _ in tasks:
            future.set_result((b"ok", None))
    assert len(loop.callbacks) == capacity and not seen
    loop.drain()
    assert seen == [(None, "busy")] * spare + [(b"ok", None)] * (
        mesh_http.MAX_CLIENT_PENDING + mesh_http.MAX_PROBE_PENDING)
    assert transport.completion_refused == 5
    transport.request("127.0.0.1:0", b"sync\n{}", lambda *args: seen.append(args))
    loop.drain()
    assert seen[-1] == (None, "unreachable")


def test_notice_lane_refusal_returns_permit_and_never_runs_worker_callback(rpc, monkeypatch):
    transport, loop = rpc
    seen = []
    monkeypatch.setattr(loop, "call_soon_threadsafe", lambda run: False)
    monkeypatch.setattr(loop, "call_soon_completion", lambda run: False)
    for _ in range(20):
        transport.request("127.0.0.1:0", b"sync\n{}", lambda *args: seen.append(args))
    assert not seen and transport.completion_refused == 20
    monkeypatch.setattr(loop, "call_soon_completion", lambda run: (loop.callbacks.append(run), True)[1])
    transport.request("127.0.0.1:0", b"sync\n{}", lambda *args: seen.append(args))
    assert not seen and len(loop.callbacks) == 1
    loop.drain()
    assert seen == [(None, "unreachable")]


def test_close_fences_queued_overflow_notice(rpc, monkeypatch):
    transport, loop = rpc
    seen = []
    monkeypatch.setattr(loop, "call_soon_threadsafe", lambda run: False)
    transport.request("127.0.0.1:0", b"sync\n{}", lambda *args: seen.append(args))
    assert len(loop.callbacks) == 1
    transport.close()
    loop.drain()
    assert not seen


def test_dripped_request_body_has_an_absolute_read_deadline(rpc, monkeypatch):
    """A peer dripping a request body must be cut off by an absolute deadline (#1230)."""
    transport, _loop = rpc
    monkeypatch.setattr(mesh_http, "REQUEST_READ_DEADLINE_S", 0.6, raising=False)
    calls = []
    transport.set_handler(lambda *args: calls.append(args) or b"ok")
    sock = socket.create_connection(("127.0.0.1", transport.port), timeout=5)
    started = time.monotonic()
    closed_after = None
    try:
        sock.sendall(b"POST " + mesh_http.PATH.encode() + b" HTTP/1.1\r\n"
                     b"Content-Length: 100\r\n\r\n")
        for _ in range(30):  # 30 x 0.2s = 6s of drip, each gap far below the socket timeout
            time.sleep(0.2)
            try:
                sock.sendall(b"x")
                sock.settimeout(0.01)
                if sock.recv(1) == b"":
                    closed_after = time.monotonic() - started
                    break
            except socket.timeout:
                continue
            except OSError:
                closed_after = time.monotonic() - started
                break
            closed_after = time.monotonic() - started
            break
    finally:
        sock.close()
    assert closed_after is not None
    assert not calls


def test_dripped_request_headers_have_an_absolute_read_deadline(rpc, monkeypatch):
    """A peer dripping header bytes must not hold a connection slot indefinitely (#1230)."""
    transport, _loop = rpc
    monkeypatch.setattr(mesh_http, "HEADER_READ_DEADLINE_S", 0.6, raising=False)
    sock = socket.create_connection(("127.0.0.1", transport.port), timeout=5)
    closed = False
    try:
        sock.sendall(b"POST " + mesh_http.PATH.encode() + b" HTTP/1.1\r\n")
        for _ in range(30):  # 6s of one-byte header drip, each gap far below the socket timeout
            time.sleep(0.2)
            try:
                sock.sendall(b"X")
                sock.settimeout(0.01)
                if sock.recv(1) == b"":
                    closed = True
                    break
            except socket.timeout:
                continue
            except OSError:
                closed = True
                break
    finally:
        sock.close()
    assert closed


def test_bulk_replication_cannot_queue_control_commands_out_of_the_client_lane(rpc):
    """Control kinds keep reserved client admission while bulk sync/push is saturated (#1230)."""
    transport, loop = rpc
    results = []
    def cb(*args):
        results.append(args)

    for kind in (b"sync", b"push"):
        for _ in range(mesh_http.MAX_CLIENT_PENDING):
            transport.request("127.0.0.1:8888", kind + b"\n{}", cb)
    assert len(transport._runtime.tasks["network"]) == mesh_http.MAX_CLIENT_BULK_PENDING
    loop.drain()
    assert results == [(None, "busy")] * (2 * mesh_http.MAX_CLIENT_PENDING
                                          - mesh_http.MAX_CLIENT_BULK_PENDING)
    results.clear()
    reserved = mesh_http.MAX_CLIENT_PENDING - mesh_http.MAX_CLIENT_BULK_PENDING
    assert reserved > 0
    for _ in range(reserved):
        transport.request("127.0.0.1:8888", b"acquisition_job\n{}", cb)
    loop.drain()
    assert results == []  # every control command was admitted, none refused busy
    assert len(transport._runtime.tasks["network"]) == mesh_http.MAX_CLIENT_PENDING
    # Retiring a bulk request returns its bulk admission.
    _work, future, _scope = transport._runtime.tasks["network"][0]
    future.set_result((b"ok", None))
    loop.drain()
    transport.request("127.0.0.1:8888", b"sync\n{}", cb)
    assert len(transport._runtime.tasks["network"]) == mesh_http.MAX_CLIENT_PENDING + 1


def test_bulk_inbound_replication_cannot_take_control_callback_slots(rpc, monkeypatch):
    """Many peers replicating at once leave reserved inbound slots for control kinds (#1230)."""
    transport, loop = rpc
    transport.set_handler(lambda *_a: b"ok")
    monkeypatch.setattr(mesh_http, "SERVE_TIMEOUT_S", 0)
    admitted = 0
    for peer in range(mesh_http.MAX_INBOUND_PENDING):  # one request from each of many peers
        try:
            transport._call(f"10.0.0.{peer + 1}", b"sync\n{}")
            admitted += 1
        except mesh_http._InboundBusy:
            pass
    assert admitted == mesh_http.MAX_INBOUND_BULK_PENDING
    reserved = mesh_http.MAX_INBOUND_PENDING - mesh_http.MAX_INBOUND_BULK_PENDING
    assert reserved > 0
    for peer in range(reserved):  # control commands from further peers are still admitted
        assert transport._call(f"10.0.1.{peer + 1}", b"acquisition_job\n{}") is None
    loop.drain()
    assert transport._peer_pending == {}
    # Retired bulk admission is returned.
    for peer in range(mesh_http.MAX_INBOUND_BULK_PENDING):
        assert transport._call(f"10.0.2.{peer + 1}", b"push\n{}") is None
    loop.drain()
