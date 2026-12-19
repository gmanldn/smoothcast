"""Demand-driven reads use only requested blocks, with bounded cache and workers."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from browser_range_source import BrowserRangeSource
from growing_file import Cancelled, Stalled


def test_seek_fetches_only_requested_blocks_and_evicts_oldest():
    data = bytes(range(31))
    requests = []

    def fetch(offset, length, timeout):
        assert timeout > 0
        requests.append((offset, length))
        return data[offset:offset + length]

    source = BrowserRangeSource(len(data), fetch, block_bytes=4, cache_bytes=8)
    assert source.read(1, 2) == data[1:3]
    assert source.read(2, 2) == data[2:4]
    assert source.read(29, 9) == data[29:31]
    assert requests == [(0, 4), (28, 3)]
    assert source.read(16, 1) == data[16:17]
    assert source.read(29, 1) == data[29:30]
    assert source.read(0, 4) == data[:4]
    assert requests == [(0, 4), (28, 3), (16, 4), (0, 4)]
    assert source.read(31, 1) == b""


def test_concurrent_reads_share_one_fetch():
    entered, release = threading.Event(), threading.Event()
    requests = []

    def fetch(offset, length, timeout):
        requests.append((offset, length))
        entered.set()
        assert release.wait(timeout)
        return b"abcd"

    source = BrowserRangeSource(8, fetch, block_bytes=4, cache_bytes=8)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(source.read, 0, 2)
        try:
            assert entered.wait(2)
            second = pool.submit(source.read, 2, 2)
        finally:
            release.set()
        assert first.result(timeout=2) == b"ab"
        assert second.result(timeout=2) == b"cd"
    assert requests == [(0, 4)]


def test_cancel_fences_inflight_response():
    entered, release = threading.Event(), threading.Event()

    def fetch(offset, length, timeout):
        entered.set()
        assert release.wait(timeout)
        return b"x" * length

    source = BrowserRangeSource(8, fetch, block_bytes=4, cache_bytes=8)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(source.read, 0, 4)
        try:
            assert entered.wait(2)
            source.cancel()
        finally:
            release.set()
        with pytest.raises(Cancelled):
            pending.result(timeout=2)
    with pytest.raises(Cancelled):
        source.read(0, 1)


def test_short_response_is_not_cached_and_next_read_can_retry():
    replies = iter([b"x", b"abcd"])
    source = BrowserRangeSource(8, lambda *_: next(replies),
                                block_bytes=4, cache_bytes=8)
    with pytest.raises(Stalled):
        source.read(0, 4)
    assert source.read(0, 4) == b"abcd"


@pytest.mark.parametrize("total,block,cache", [(0, 4, 8), (8, 0, 8), (8, 4, 3)])
def test_invalid_limits(total, block, cache):
    with pytest.raises(ValueError):
        BrowserRangeSource(total, lambda *_: b"", block_bytes=block, cache_bytes=cache)
