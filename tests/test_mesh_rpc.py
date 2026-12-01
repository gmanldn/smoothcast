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
