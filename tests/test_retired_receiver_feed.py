"""A retired receiver feed must not mutate the replacement watch."""
from types import SimpleNamespace

import pytest

import receiver_watch as rw

URL = "http://127.0.0.1:5000/movie.m3u8"


def status(state="PLAYING", position=42.0, **extra):
    return {"player_state": state, "content_id": URL, "current_time": position, **extra}


class Scope:
    cancelled = False

    def wait(self, _timeout):
        return self.cancelled

    def cancel(self):
        self.cancelled = True


class Runtime:
    def __init__(self):
        self.jobs = []

    def scope(self):
        return Scope()

    def spawn_daemon(self, _name, scope, work, **_kwargs):
        self.jobs.append(lambda: work(scope))
        return SimpleNamespace(join=lambda **_kwargs: None)


class Push:
    def __init__(self, listener):
        self.listener = listener

    def select(self, _device, _enabled):
        return True

    def close(self):
        pass  # already queued callbacks can still arrive


def watch():
    events, samples = [], []
    w = rw.ReceiverWatch(events.append)
    w.on_sample = lambda info, active: samples.append((info, active))
    w.arm("film", generation=7, require_content_identity=True)
    assert w.bind_content(URL, generation=7)
    return w, events, samples


def rearm(w):
    w.arm("film", generation=8, require_content_identity=True)
    assert w.bind_content(URL, generation=8)


def test_retired_push_cannot_rewind_or_finish_replacement(monkeypatch):
    monkeypatch.setattr(rw.castctl, "supports_push_status", lambda: True)
    monkeypatch.setattr(rw.castctl, "CastStatusWatch", Push)
    w, events, samples = watch()
    runtime = Runtime()
    old = rw.StatusFeed(w, runtime=runtime)
    old.start("old-tv")
    callback = old._push.listener
    callback(status())
    old.close()
    rearm(w)
    new = rw.StatusFeed(w, runtime=runtime)
    new.start("new-tv")
    try:
        current = status(position=1802)
        new._push.listener(current)
        callback(status(position=0.25))
        callback(status("IDLE", 0, idle_reason="FINISHED"))
        assert samples[-1] == (current, True)
        assert len(samples) == 2 and not events and w.item == "film"
        new._push.listener(status("IDLE", 0, idle_reason="FINISHED"))
        assert len(events) == 1 and events[0].generation == 8
    finally:
        new.close()


def test_samples_pushed_inside_subscribe_and_close_meet_a_settled_token(monkeypatch):
    """Subscribe can replay cached status and close can flush it, both before returning (#9115)."""
    first, late = status(position=42.0), status("IDLE", 0, idle_reason="FINISHED")

    class EagerPush(Push):
        def select(self, _device, _enabled):
            self.listener(first)
            return True

        def close(self):
            self.listener(late)

    monkeypatch.setattr(rw.castctl, "supports_push_status", lambda: True)
    monkeypatch.setattr(rw.castctl, "CastStatusWatch", EagerPush)
    w, events, samples = watch()
    feed = rw.StatusFeed(w, runtime=Runtime())
    feed.start("tv")
    assert samples == [(first, True)]  # bound before subscribing: not lost
    feed.close()
    assert samples == [(first, True)]  # retired before closing: not delivered
    assert not events and w.item == "film"


@pytest.mark.parametrize("push", [False, True])
def test_read_finishing_after_close_cannot_finish_replacement(monkeypatch, push):
    monkeypatch.setattr(rw.castctl, "supports_push_status", lambda: push)
    monkeypatch.setattr(rw.castctl, "CastStatusWatch", Push)
    w, events, samples = watch()
    runtime = Runtime()
    new = rw.StatusFeed(w, runtime=runtime)

    def read(_device):
        old.close()
        rearm(w)
        new.start("new-tv")
        w.feed(status(position=1802))
        return status("IDLE", 0, idle_reason="FINISHED")

    old = rw.StatusFeed(w, runtime=runtime, info=read)
    old.start("old-tv")
    try:
        w.feed(status())
        if push:
            old._push.listener(None)  # loss-confirmation read
        runtime.jobs[0]()
        assert not events and w.item == "film"
        assert samples[-1] == (status(position=1802), True)
    finally:
        old.close()
        new.close()


def test_late_retirement_cannot_revoke_new_feed_token():
    w, events, samples = watch()
    old, new = object(), object()
    w.bind_feed(old)
    w.bind_feed(new)
    w.retire_feed(old)
    w.feed(status(position=1802), feed_token=new)
    w.feed(status(position=0.25), feed_token=old)
    assert samples == [(status(position=1802), True)] and not events
    w.retire_feed(new)
    w.feed(status("IDLE", 0, idle_reason="FINISHED"), feed_token=new)
    assert not events and w.item == "film"
