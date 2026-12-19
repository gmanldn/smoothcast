"""The mesh RPC wire contract, exercised at both ends of the simulated link."""
from random import Random

import pytest

from mesh_rpc import MAX_RPC_BYTES, RETRYABLE_BUSY, RpcRouter, encode_request
from mesh_sim import SimClock, SimNetwork


@pytest.fixture
def link():
    clock = SimClock()
    network = SimNetwork(clock, Random(0))
    return clock, network.attach("192.168.1.2"), network.attach("192.168.1.3")


INVALID_OBJECTS = [
    pytest.param(b"", id="empty"),
    pytest.param(b"[]", id="array"),
    pytest.param(b'{"future":', id="truncated"),
    pytest.param(b'{"future":"\xff"}', id="non-utf8"),
    pytest.param(b'{"future":{"x":1,"x":2}}', id="duplicate"),
    pytest.param(b'{"future":[NaN]}', id="nan"),
    pytest.param(b'{"future":[Infinity]}', id="inf"),
    pytest.param(b'{"future":[-Infinity]}', id="negative-inf"),
    pytest.param(b'{"future":[1e999]}', id="overflow"),
    pytest.param(b" " * (MAX_RPC_BYTES - 1) + b"{}", id="oversize"),
]


@pytest.mark.parametrize("body", INVALID_OBJECTS)
def test_bad_requests_are_refused_before_dispatch(link, body):
    clock, client, server = link
    received = []
    router = RpcRouter(server)
    router.register("echo", lambda source, value: received.append(value) or {})
    results = []
    client.request(server.address, b"echo\n" + body, lambda r, e: results.append((r, e)))
    clock.advance(3)
    assert results == [(None, "refused")]
    assert received == []


@pytest.mark.parametrize("reply", INVALID_OBJECTS)
def test_bad_replies_are_reported_as_protocol_errors(link, reply):
    clock, client, server = link
    server.set_request_handler(lambda source, payload: reply)
    results = []
    RpcRouter(client).call(server.address, "echo", {}, lambda r, e: results.append((r, e)))
    clock.advance(3)
    assert results == [(None, "protocol")]


def test_request_requires_a_separator(link):
    clock, client, server = link
    RpcRouter(server).register("echo", lambda source, body: {})
    results = []
    client.request(server.address, b"echo", lambda r, e: results.append((r, e)))
    clock.advance(3)
    assert results == [(None, "refused")]


@pytest.mark.parametrize("body", [[], {"x": float("nan")}, {"x": "a" * MAX_RPC_BYTES}])
def test_invalid_local_request_is_never_sent(link, body):
    _clock, client, server = link
    results = []
    RpcRouter(client).call(server.address, "echo", body, lambda r, e: results.append((r, e)))
    assert results == [(None, "invalid")]


def test_retryable_busy_is_preserved_by_rpc_client_facade():
    class BusyTransport:
        def set_request_handler(self, _handler):
            pass

        def request(self, _address, _payload, callback, _timeout):
            callback(None, RETRYABLE_BUSY)

    results = []
    router = RpcRouter(BusyTransport())
    router.call("192.168.1.3:1", "mutate", {},
                lambda reply, error: results.append((reply, error)))
    assert results == [(None, "busy")]


@pytest.mark.parametrize("reply", [[], {"x": float("nan")}, {"x": "a" * MAX_RPC_BYTES}])
def test_invalid_handler_reply_is_refused(link, reply):
    clock, client, server = link
    RpcRouter(server).register("echo", lambda source, body: reply)
    results = []
    RpcRouter(client).call(server.address, "echo", {}, lambda r, e: results.append((r, e)))
    clock.advance(3)
    assert results == [(None, "refused")]


def test_round_trip_accepts_exact_byte_limits_and_additive_fields(link):
    clock, client, server = link
    body = {
        "future": "x" * (MAX_RPC_BYTES - len(b'echo\n{"future":"","scale":1.5}')),
        "scale": 1.5,
    }
    reply = {"future": "y" * (MAX_RPC_BYTES - len(b'{"future":""}'))}
    received = []
    RpcRouter(server).register(
        "echo", lambda source, value: received.append((source, value)) or reply,
    )
    results = []
    assert len(encode_request("echo", body)) == MAX_RPC_BYTES
    RpcRouter(client).call(server.address, "echo", body, lambda r, e: results.append((r, e)))
    clock.advance(3)
    assert received == [(client.address, body)]
    assert results == [(reply, None)]


def _call(clock, client, server, kind="echo"):
    results = []
    client.request(server.address, kind.encode() + b"\n{}", lambda r, e: results.append((r, e)))
    clock.advance(3)
    return results


def test_handler_time_is_attributed_per_kind_and_slow_handlers_are_counted(link):
    clock, client, server = link
    router = RpcRouter(server, clock=clock)
    router.register("echo", lambda source, value: {})
    router.register("slowpoke", lambda source, value: clock.advance(0.25) or {})
    for _ in range(3):
        _call(clock, client, server, "echo")
    _call(clock, client, server, "slowpoke")
    timing = router.timing.snapshot()
    assert timing["echo"]["count"] == 3 and timing["echo"]["max_ms"] == 0
    assert timing["slowpoke"] == {"count": 1, "p95_ms": 250.0, "max_ms": 250.0}
    assert router.timing.slow == 1


def test_a_raising_handler_is_still_timed_and_a_refused_request_is_not(link):
    clock, client, server = link
    router = RpcRouter(server, clock=clock)

    def boom(source, value):
        clock.advance(0.5)
        raise RuntimeError("callback failed")

    router.register("boom", boom)
    assert _call(clock, client, server, "boom") == [(None, "refused")]
    assert router.errors == 1 and router.timing.slow == 1
    assert router.timing.snapshot()["boom"]["max_ms"] == 500.0
    _call(clock, client, server, "unregistered")
    assert set(router.timing.snapshot()) == {"boom"}


def test_handler_timing_memory_is_bounded(link):
    from mesh_rpc_timing import SAMPLES as HANDLER_SAMPLES
    clock, client, server = link
    router = RpcRouter(server, clock=clock)
    router.register("echo", lambda source, value: clock.advance(0.001) or {})
    for _ in range(HANDLER_SAMPLES + 20):
        _call(clock, client, server)
    assert router.timing.snapshot()["echo"]["count"] == HANDLER_SAMPLES


DEEP = b'{"a":' * 20000 + b"1" + b"}" * 20000


@pytest.mark.parametrize("body", [
    pytest.param(DEEP, id="deeply-nested"),
    pytest.param(b'{"n":' + b"9" * 5000 + b"}", id="huge-integer"),
    pytest.param(b'\x00{"x":1}', id="leading-nul"),
    pytest.param(b'{"x":1}{"y":2}', id="trailing-document"),
])
def test_hostile_bodies_are_counted_and_never_dispatched(link, body):
    clock, client, server = link
    received = []
    router = RpcRouter(server)
    router.register("echo", lambda source, value: received.append(value) or {})
    results = []
    client.request(server.address, b"echo\n" + body, lambda r, e: results.append((r, e)))
    clock.advance(3)
    assert results == [(None, "refused")] and received == [] and router.errors == 1


@pytest.mark.parametrize("head", [b"ECHO", b"\xc3\xa9cho", b"", b"echo" + b"x" * 40, b"1echo"])
def test_malformed_kinds_are_refused(link, head):
    clock, client, server = link
    router = RpcRouter(server)
    router.register("echo", lambda source, value: {})
    results = []
    client.request(server.address, head + b"\n{}", lambda r, e: results.append((r, e)))
    clock.advance(3)
    assert results == [(None, "refused")]
