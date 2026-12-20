"""Direct (range-backed) MP4 cast over the browser-range source (Refs #7977).

Test-only measurement: a fake slow range reader and a fake clock drive the real
``BrowserRangeSource`` and ``RangeSession``. No sockets, receivers or threads.
The decoder loop mirrors ``growing_http._Handler._serve`` (sequential reads,
Stalled/Cancelled ends the response cleanly).
"""
from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import browser_range_source
from browser_range_source import BLOCK_BYTES, BrowserRangeSource
from browser_range_transport import RangeSession
from growing_file import Cancelled, Stalled

TOTAL = 8 * BLOCK_BYTES
BITRATE = 1_000_000  # bytes/s the receiver consumes


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


class SlowReader:
    """Serves each block at ``rate`` bytes/s of fake time; may stall or vanish."""

    def __init__(self, clock: FakeClock, rate: float) -> None:
        self.clock, self.rate = clock, rate
        self.requests: list[tuple[int, int]] = []
        self.fail_after: int | None = None  # requests served before vanishing
        self.stall_once_at: int | None = None

    def __call__(self, offset: int, length: int, timeout: float) -> bytes:
        assert timeout > 0
        self.requests.append((offset, length))
        if self.fail_after is not None and len(self.requests) > self.fail_after:
            self.clock.now += timeout  # nobody answers until the deadline
            raise Stalled()
        if self.stall_once_at == offset:
            self.stall_once_at = None
            self.clock.now += timeout
            raise Stalled()
        self.clock.now += length / self.rate
        return bytes([offset // BLOCK_BYTES % 251]) * length


@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(browser_range_source, "time", SimpleNamespace(monotonic=fake.monotonic))
    return fake


def play(source, clock, *, start_budget=2.0):
    """Sequential decoder read; returns (bytes_read, first_block_time, underruns, ended)."""
    pos, t0, first, underruns, ended = 0, clock.now, None, 0, "eof"
    played_until = None  # fake time at which the playback buffer runs dry
    while pos < source.total:
        before = clock.now
        try:
            data = source.read(pos, BLOCK_BYTES, wait=10.0, stall=30.0)
        except (Stalled, Cancelled):
            ended = "closed"
            break
        if first is None:
            first = clock.now - t0
            played_until = clock.now
        else:
            if before > played_until:
                underruns += 1
                played_until = clock.now
            played_until += len(data) / BITRATE
        pos += len(data)
    return pos, first, underruns, ended


def test_playback_can_start_after_first_range(clock):
    reader = SlowReader(clock, rate=BITRATE * 4)
    source = BrowserRangeSource(TOTAL, reader)
    first = source.read(0, 1024)
    assert len(first) == 1024
    assert reader.requests == [(0, BLOCK_BYTES)]  # only one range before start
    assert clock.now - 1000.0 < 1.0


def test_slow_reader_above_bitrate_plays_without_underrun(clock):
    reader = SlowReader(clock, rate=BITRATE * 1.5)
    source = BrowserRangeSource(TOTAL, reader)
    pos, first, underruns, ended = play(source, clock)
    assert (pos, ended, underruns) == (TOTAL, "eof", 0)
    assert first < 1.0
    assert len(reader.requests) == 8


def test_reader_below_bitrate_underruns_but_completes(clock):
    reader = SlowReader(clock, rate=BITRATE * 0.5)
    source = BrowserRangeSource(TOTAL, reader)
    pos, _first, underruns, ended = play(source, clock)
    assert (pos, ended) == (TOTAL, "eof")
    assert underruns > 0


def test_stall_then_recovery_keeps_source_open(clock):
    reader = SlowReader(clock, rate=BITRATE * 2)
    reader.stall_once_at = 3 * BLOCK_BYTES
    source = BrowserRangeSource(TOTAL, reader)
    for block in range(3):
        assert source.read(block * BLOCK_BYTES, BLOCK_BYTES)
    with pytest.raises(Stalled):
        source.read(3 * BLOCK_BYTES, BLOCK_BYTES)
    # Not cancelled: cached blocks still serve and the stalled block retries.
    assert source.read(0, 16)
    assert len(source.read(3 * BLOCK_BYTES, BLOCK_BYTES)) == BLOCK_BYTES
    pos, _f, _u, ended = play(source, clock)
    assert (pos, ended) == (TOTAL, "eof")


def test_reader_disappearing_mid_play_ends_stream_cleanly(clock):
    reader = SlowReader(clock, rate=BITRATE * 2)
    reader.fail_after = 3
    source = BrowserRangeSource(TOTAL, reader)
    pos, _first, _u, ended = play(source, clock)
    assert ended == "closed"
    assert pos == 3 * BLOCK_BYTES  # bytes already received were delivered
    # Time spent waiting is bounded by the read wait, not unbounded.
    assert clock.now - 1000.0 < 3 * BLOCK_BYTES / (BITRATE * 2) + 10.5


def test_session_close_mid_play_cancels_decoder_read(clock):
    session = RangeSession("a" * 64, TOTAL)
    session.source._fetch = lambda o, n, t: b"\0" * n
    assert session.read(0, 16)
    session.close()
    with pytest.raises(Cancelled):
        session.read(BLOCK_BYTES, 16)
    with pytest.raises(Cancelled):
        session.fetch(0, 16, 1.0)
    assert not session.is_serving()


def test_heartbeat_loss_marks_session_not_serving(clock, monkeypatch):
    import browser_range_transport as transport
    monkeypatch.setattr(transport, "time", SimpleNamespace(monotonic=clock.monotonic))
    session = RangeSession("b" * 64, TOTAL)
    session.poll("b" * 64)
    assert session.is_serving()
    clock.now += transport.SERVING_WINDOW + 0.1
    assert not session.is_serving()  # guest vanished; source itself still open
    session.close()
