"""Issue #40: sparse hover caches must not affect exact frame-step or casting."""
from __future__ import annotations

import screenshot


def test_sparse_cache_reuses_bins_and_bounds_memory_and_generation():
    cache = screenshot.SparseFrameCache(interval=10, max_entries=2)
    k = cache.key("film.mkv", 1, 0, 12.1)
    assert k == cache.key("film.mkv", 1, 0, 19.9)
    assert cache.sample(19.9) == 10.0
    cache.put(k, b"\xff\xd8frame")
    assert cache.get(k) == b"\xff\xd8frame"
    assert cache.get(cache.key("film.mkv", 2, 0, 12.1)) is None
    assert cache.get(cache.key("film.mkv", 1, 1, 12.1)) is None
    cache.put(cache.key("film.mkv", 1, 0, 20), b"\xff\xd8second")
    cache.get(k)
    cache.put(cache.key("film.mkv", 1, 0, 30), b"\xff\xd8third")
    assert cache.get(cache.key("film.mkv", 1, 0, 20)) is None
    assert len(cache._images) == 2
    cache.put(cache.key("film.mkv", 1, 0, 40), b"not jpeg")
    assert len(cache._images) == 2


def test_cache_rejects_invalid_limits_and_handles_unknown_positions():
    for interval, size in ((0, 10), (float("nan"), 10), (10, 0)):
        try:
            screenshot.SparseFrameCache(interval, size)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid cache accepted")
    cache = screenshot.SparseFrameCache()
    for position in (float("nan"), float("inf"), -5, "bad"):
        assert cache.sample(position) == 0


def test_nearby_returns_only_same_source_generation_and_stream_in_time_order():
    cache = screenshot.SparseFrameCache(interval=10, max_entries=8)
    for position in (0, 10, 20, 30):
        cache.put(cache.key("film.mkv", 4, 2, position),
                  b"\xff\xd8" + str(position).encode())
    cache.put(cache.key("other.mkv", 4, 2, 20), b"\xff\xd8other")
    cache.put(cache.key("film.mkv", 3, 2, 20), b"\xff\xd8old")
    cache.put(cache.key("film.mkv", 4, 1, 20), b"\xff\xd8stream")

    frames = cache.nearby("film.mkv", 4, 2, 19, radius=2)
    assert frames == [(0, b"\xff\xd80"), (10, b"\xff\xd810"),
                      (20, b"\xff\xd820"), (30, b"\xff\xd830")]
    assert len(cache.nearby("film.mkv", 4, 2, 19, limit=2)) == 2
    assert cache.nearby("film.mkv", 4, 2, 19, limit=0) == []
