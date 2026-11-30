"""Owner isolation and deadline fencing for browser media byte requests."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from browser_range_transport import MAX_SOURCES, RangeRegistry
from growing_file import Cancelled, Stalled

OWNER = "a" * 64
OTHER = "b" * 64


def request_for(session):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        request = session.poll(OWNER)
        if request is not None:
            return request
        time.sleep(0.001)
    raise AssertionError("decoder did not request bytes")


def test_exact_owner_bound_range_reply_and_duplicate_rejection():
    registry = RangeRegistry()
    session = registry.create(OWNER, 8)
    assert registry.get(OTHER, session.id) is None
    assert registry.get(OWNER, session.id) is session
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(session.fetch, 4, 4, 3)
        try:
            request = request_for(session)
            assert (request["offset"], request["length"]) == (4, 4)
            with pytest.raises(PermissionError):
                session.poll(OTHER)
            with pytest.raises(PermissionError):
                session.reply(OTHER, request["id"], b"abcd")
            assert not session.reply(OWNER, "wrong-id", b"abcd")
            assert not session.reply(OWNER, request["id"], b"a")
            assert session.reply(OWNER, request["id"], b"abcd")
            assert not session.reply(OWNER, request["id"], b"abcd")
            assert pending.result(timeout=2) == b"abcd"
        finally:
            registry.close()


def test_timeout_and_new_request_fence_late_reply():
    registry = RangeRegistry()
    session = registry.create(OWNER, 8)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            pending = pool.submit(session.fetch, 0, 4, 0.5)
            old = request_for(session)
            with pytest.raises(Stalled):
                pending.result(timeout=2)
            pending = pool.submit(session.fetch, 0, 4, 3)
            new = request_for(session)
            assert new["id"] != old["id"]
            assert not session.reply(OWNER, old["id"], b"old!")
            assert session.reply(OWNER, new["id"], b"new!")
            assert pending.result(timeout=2) == b"new!"
        finally:
            registry.close()


def test_revoke_owner_wakes_decoder_and_discards_source():
    registry = RangeRegistry()
    session = registry.create(OWNER, 8)
    other = registry.create(OTHER, 8)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(session.source.read, 0, 2)
        try:
            request = request_for(session)
            registry.retain_owner_keys(lambda key: key == OTHER)
            with pytest.raises(Cancelled):
                pending.result(timeout=2)
            assert not session.reply(OWNER, request["id"], b"abcdefgh")
            assert registry.get(OWNER, session.id) is None
            assert registry.get(OTHER, other.id) is other
        finally:
            registry.close()


def test_registry_capacity_and_close_are_bounded():
    registry = RangeRegistry()
    with pytest.raises(ValueError):
        registry.create("invalid", 8)
    sessions = [registry.create(OWNER, 8) for _ in range(MAX_SOURCES)]
    with pytest.raises(Stalled):
        registry.create(OWNER, 8)
    registry.remove(sessions[0].id)
    registry.create(OWNER, 8)
    registry.close()
    with pytest.raises(Stalled):
        registry.create(OWNER, 8)
