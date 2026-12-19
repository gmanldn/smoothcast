"""Hermetic scrub-cache tests: no receiver, GUI or actual decoder."""
from pathlib import Path

from web_scrub_preview import (MAX_FRAMES, MAX_JPEG_BYTES, PREFETCH_MAX_FAILURES,
                               PREFETCH_SECONDS, ScrubPreview, Source)

JPEG = b"\xff\xd8frame\xff\xd9"


def make_preview():
    jobs = []
    calls = []
    now = [0.0]

    def decode(source, position):
        calls.append((source.session_id, position))
        return JPEG

    preview = ScrubPreview(jobs.append, decoder=decode, clock=lambda: now[0])
    preview.set_source(Source("a", Path.cwd() / "fixture.mkv", 100, 0))
    return preview, jobs, calls, now


def test_cache_is_nonblocking_single_flight_and_labels_actual_sample():
    preview, jobs, calls, _ = make_preview()
    assert preview.request("a", 11.2) is None
    assert preview.request("a", 50) is None
    assert len(jobs) == 1 and not calls
    jobs.pop()()
    assert preview.request("a", 11.8).position == 10
    assert not jobs
    assert preview.request("a", 13).position == 10
    jobs.pop()()
    assert preview.request("a", 13).position == 12
    assert preview.request("a", 13.25, exact=True).position == 12
    jobs.pop()()
    assert preview.request("a", 13.25, exact=True).position == 13.25


def test_source_change_discards_late_frame_and_rejects_other_session():
    preview, jobs, calls, _ = make_preview()
    preview.request("a", 8)
    preview.set_source(Source("b", Path.cwd() / "other.mkv", 80, 0))
    assert preview.request("a", 8) is None
    assert preview.request("b", 8) is None
    jobs.pop()()
    assert not calls
    assert preview.request("b", 8) is None
    jobs.pop()()
    assert calls == [("b", 8)]
    assert preview.request("b", 8).jpeg == JPEG
    preview.set_source(None)
    assert preview.request("b", 8) is None


def test_invalid_positions_and_congestion_do_not_schedule():
    preview, jobs, _, _ = make_preview()
    for value in (-1, 101, float("nan"), float("inf"), True, "1"):
        assert preview.request("a", value) is None
    assert preview.request("a", 4, allow_decode=False) is None
    assert not jobs


def test_oversize_decode_is_not_cached_and_retries_are_bounded():
    jobs = []
    now = [0.0]
    preview = ScrubPreview(jobs.append, clock=lambda: now[0],
                           decoder=lambda *_: b"\xff\xd8" + b"x" * MAX_JPEG_BYTES + b"\xff\xd9")
    preview.set_source(Source("a", Path.cwd() / "fixture.mkv", 100, 0))
    preview.request("a", 4)
    jobs.pop()()
    assert preview.request("a", 4) is None and not jobs
    now[0] = 3.0
    preview.request("a", 4)
    assert len(jobs) == 1


def test_prefetch_backfills_one_at_a_time_and_serves_a_cached_still_instantly():
    preview, jobs, calls, _ = make_preview()
    preview.prefetch(0)
    assert len(jobs) == 1 and not calls       # one lazy step queued, nothing decoded yet
    jobs.pop()()
    assert calls == [("a", 0.0)]
    assert len(jobs) == 1                     # the next slot is queued, still single-flight
    jobs.pop()()
    assert calls == [("a", 0.0), ("a", 5.0)]
    # The prefetched still answers immediately without scheduling another decode.
    assert preview.request("a", 5.4) == preview.request("a", 5.4)
    assert preview.request("a", 5.4).jpeg == JPEG


def test_source_change_cancels_a_running_prefetch():
    preview, jobs, calls, _ = make_preview()
    preview.prefetch(0)
    jobs.pop()()                              # decode slot 0, queue slot 5
    preview.set_source(Source("b", Path.cwd() / "other.mkv", 60, 0))
    jobs.pop()()                              # the late slot-5 decode is fenced out
    assert calls == [("a", 0.0)]
    assert not jobs                           # and the walk does not continue


def test_prefetch_walk_stops_at_the_cache_bound_and_the_source_end():
    jobs, calls = [], []
    preview = ScrubPreview(jobs.append, decoder=lambda _s, p: (calls.append(p) or JPEG),
                           clock=lambda: 0.0)
    preview.set_source(Source("a", Path.cwd() / "long.mkv", 10_000, 0))
    preview.prefetch(0)
    while jobs:
        jobs.pop()()
    assert calls == [index * PREFETCH_SECONDS for index in range(MAX_FRAMES)]
    assert not jobs

    jobs.clear()
    calls.clear()
    preview.set_source(Source("b", Path.cwd() / "short.mkv", 12, 0))
    preview.prefetch(0)
    while jobs:
        jobs.pop()()
    assert calls == [0.0, 5.0, 10.0]          # never past the finite runtime


def test_prefetch_gives_up_after_repeated_decode_failures():
    jobs, calls = [], []

    def broken(_source, position):
        calls.append(position)
        raise RuntimeError("decode failed")

    preview = ScrubPreview(jobs.append, decoder=broken, clock=lambda: 0.0)
    preview.set_source(Source("a", Path.cwd() / "bad.mkv", 500, 0))
    preview.prefetch(0)
    while jobs:
        jobs.pop()()
    assert calls == [index * PREFETCH_SECONDS for index in range(PREFETCH_MAX_FAILURES)]
    assert not jobs
