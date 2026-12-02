"""Hermetic scrub-cache tests: no receiver, GUI or actual decoder."""
from pathlib import Path

from web_scrub_preview import MAX_JPEG_BYTES, ScrubPreview, Source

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
