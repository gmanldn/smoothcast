"""A stalled early-cast read ends in seconds once the guest stops serving the index (#7977)."""
import time

import pytest

from growing_http import GUEST_GONE_STALL, PartialFile, Stalled


class _Index:
    def __init__(self, serving):
        self.serving_now = serving

    def is_serving(self):
        return self.serving_now

    def serving(self):
        return self.serving_now


@pytest.fixture
def clock(monkeypatch):
    now = {"t": 0.0}
    monkeypatch.setattr(time, "sleep", lambda seconds: now.__setitem__("t", now["t"] + seconds))
    return now


def _file(tmp_path, clock, index):
    path = tmp_path / "u.partial"
    path.write_bytes(b"x" * 100)
    part = PartialFile(path, 10_000, lambda: (100, 0.0), clock=lambda: clock["t"])
    part.index = index
    return part


def _stall_seconds(part, clock):
    with pytest.raises(Stalled):
        part.read(100, 10, wait=600.0, stall=30.0)
    return clock["t"]


def test_gone_guest_ends_the_stall_after_the_short_bound(tmp_path, clock):
    part = _file(tmp_path, clock, _Index(False))
    assert GUEST_GONE_STALL <= _stall_seconds(part, clock) < GUEST_GONE_STALL + 1


def test_received_bytes_still_drain_before_the_short_stall(tmp_path, clock):
    part = _file(tmp_path, clock, _Index(False))
    clock["t"] = 100.0
    assert part.read(0, 100) == b"x" * 100


def test_serving_guest_keeps_the_full_stall(tmp_path, clock):
    assert _stall_seconds(_file(tmp_path, clock, _Index(True)), clock) >= 30.0


def test_no_index_keeps_the_full_stall(tmp_path, clock):
    assert _stall_seconds(_file(tmp_path, clock, None), clock) >= 30.0
