"""Do not let a sparse receiver sample rewind an exact resumed stream."""
import pytest

import headless_position as hp
import receiver_watch as rw

URL = "http://127.0.0.1:5000/resumed.m3u8"


def status(state, current=60.0, **extra):
    return {"player_state": state, "current_time": current, "content_id": URL, **extra}


def world(monkeypatch, *, exact=True):
    monkeypatch.setattr(hp.time, "monotonic", lambda: 100.0)
    clock = hp.StreamClock()
    clock.start(1800.0, 7200.0, confirmed=False)
    samples, events = [], []
    watch = rw.ReceiverWatch(events.append)
    watch.arm("film", generation=7, require_content_identity=exact)
    if exact:
        assert watch.bind_content(URL, generation=7)

    def observe(info, active):
        samples.append((info, active))
        clock.observe(info, active)

    watch.on_sample = observe
    watch.feed(status("PLAYING"))
    assert clock.value() == 1860.0
    return watch, clock, samples, events


@pytest.mark.parametrize("state", ["PLAYING", "PAUSED", "BUFFERING"])
@pytest.mark.parametrize("content", ["absent", None, ""])
def test_sparse_active_status_cannot_rebase_exact_source_clock(monkeypatch, state, content):
    watch, clock, samples, events = world(monkeypatch)
    sample = status(state, 0.25, content_id=content)
    if content == "absent":
        del sample["content_id"]
    assert watch.feed(sample) is None
    assert len(samples) == 1 and not events
    assert clock.value() == 1860.0
    assert clock.display() == (1860.0, 1.0, "PLAYING")
    assert clock.duration() == 7200.0
    watch.feed(status("PAUSED", 62.0))
    assert len(samples) == 2 and samples[-1][1]
    assert clock.display() == (1862.0, 1.0, "PAUSED")


def test_legacy_receiver_still_accepts_sparse_samples(monkeypatch):
    watch, clock, samples, _ = world(monkeypatch, exact=False)
    watch.feed({"player_state": "PAUSED", "current_time": 62.0})
    assert len(samples) == 2 and samples[-1][1]
    assert clock.display() == (1862.0, 1.0, "PAUSED")


def test_unavailable_and_terminal_samples_still_freeze_clock(monkeypatch):
    watch, clock, samples, events = world(monkeypatch)
    assert watch.feed(None) is None
    assert samples[-1] == (None, False)
    assert clock.display() == (1860.0, 1.0, "BUFFERING")
    watch.feed(status("PLAYING", 63.0))
    event = watch.feed(status("IDLE", 0.0, idle_reason="FINISHED"))
    assert event.kind == rw.FINISHED and event.generation == 7
    assert events == [event] and not samples[-1][1]
    assert clock.value() == 1863.0
    assert watch.feed(status("PLAYING", 2.0)) is None
    assert clock.value() == 1863.0
