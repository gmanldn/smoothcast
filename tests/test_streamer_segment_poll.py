"""The first-segments wait must notice ready segments promptly (#5953)."""
import threading
import time
import types

import streamer


class _RecordingEvent(threading.Event):
    def __init__(self):
        super().__init__()
        self.waits: list[float] = []

    def wait(self, timeout=None):
        self.waits.append(timeout)
        return super().wait(0)  # do not really sleep


def _fake(ready):
    return types.SimpleNamespace(
        _read_progress=lambda: types.SimpleNamespace(out_time=0.0, frame=None),
        _first_segments_ready=lambda _playlist: ready(),
        ffmpeg=None, _playlist_name="fake.m3u8")


def test_the_segment_poll_interval_is_short_enough_to_notice_readiness_promptly():
    # A 250 ms poll measured about 140 ms average detection lag; the poll must be
    # at most 50 ms (about 25 ms average lag).
    cancel = _RecordingEvent()
    polls = iter([False, False, False, True])
    assert streamer.Session._wait_for_segments(
        _fake(lambda: next(polls)), 5.0, cancel=cancel)
    assert cancel.waits and max(cancel.waits) <= 0.05, cancel.waits


def test_cancel_still_ends_the_wait():
    cancel = threading.Event()
    threading.Timer(0.1, cancel.set).start()
    started = time.monotonic()
    assert streamer.Session._wait_for_segments(
        _fake(lambda: False), 30.0, cancel=cancel) is False
    assert time.monotonic() - started < 10.0   # a missed cancel costs the full 30 s
