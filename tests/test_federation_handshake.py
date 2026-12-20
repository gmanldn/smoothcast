"""Hermetic unauthenticated ingress capacity and deadline tests."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from federation_handshake import HandshakeSlots


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def test_source_limit_and_address_aliases():
    slots = HandshakeSlots(clock=Clock())
    tokens = [slots.acquire("8.8.8.8") for _ in range(4)]
    assert all(token is not None for token in tokens)
    assert slots.acquire("::ffff:8.8.8.8") is None
    assert slots.release(tokens[0])
    assert slots.acquire("::ffff:8.8.8.8") is not None
    v6 = [slots.acquire("2001:4860::1") for _ in range(4)]
    assert all(token is not None for token in v6)
    assert slots.acquire("2001:4860:0:0:0:0:0:1") is None


def test_concurrent_source_and_global_caps():
    for unique, expected in ((False, 4), (True, 16)):
        slots = HandshakeSlots(clock=Clock())
        sources = [f"8.8.8.{i}" if unique else "8.8.8.8" for i in range(1, 81)]
        with ThreadPoolExecutor(max_workers=16) as pool:
            results = list(pool.map(slots.acquire, sources))
        tokens = [token for token in results if token is not None]
        assert len(tokens) == expected
        assert len(set(tokens)) == expected
        assert all(slots.active(token) for token in tokens)


def test_expiry_does_not_recycle_live_socket_capacity():
    clock = Clock()
    slots = HandshakeSlots(clock=clock)
    tokens = [slots.acquire(f"8.8.8.{i}") for i in range(1, 17)]
    assert all(token is not None for token in tokens)
    clock.now = 9.999
    assert slots.active(tokens[0]) and slots.expired() == ()
    clock.now = 10.0
    assert not slots.active(tokens[0])
    assert set(slots.expired()) == set(tokens)
    assert slots.acquire("1.1.1.1") is None
    assert slots.release(tokens[0])
    replacement = slots.acquire("1.1.1.1")
    assert replacement is not None and slots.active(replacement)
    assert not slots.active(tokens[0]) and not slots.release(tokens[0])
    assert replacement not in slots.expired()


def test_staggered_deadlines_and_forged_handles():
    clock = Clock()
    slots = HandshakeSlots(clock=clock)
    old = slots.acquire("8.8.8.8")
    clock.now = 5.0
    new = slots.acquire("8.8.8.8")
    clock.now = 10.0
    assert slots.expired() == (old,)
    assert slots.active(new)
    for unknown in (object(), None, [], True, "token"):
        assert not slots.active(unknown)
        assert not slots.release(unknown)
    assert slots.active(new)


@pytest.mark.parametrize("source", [None, 7, "", "host.local", "8.8.8.8:6666", "::1%eth0", "a" * 200])
def test_invalid_sources_do_not_consume_capacity(source):
    slots = HandshakeSlots(clock=Clock())
    for _ in range(40):
        assert slots.acquire(source) is None
    assert slots.acquire("8.8.8.8") is not None


def test_invalid_clock_fails_closed_and_cleanup_remains_possible():
    clock = Clock()
    clock.now = 100.0
    slots = HandshakeSlots(clock=clock)
    token = slots.acquire("8.8.8.8")
    assert slots.active(token)
    for bad in (99.0, float("nan"), float("inf"), float("-inf")):
        clock.now = bad
        assert slots.acquire("1.1.1.1") is None
        assert not slots.active(token)
        assert slots.expired() == (token,)
    assert slots.release(token)
    clock.now = 101.0
    assert slots.acquire("1.1.1.1") is None
    assert not slots.active(token)
