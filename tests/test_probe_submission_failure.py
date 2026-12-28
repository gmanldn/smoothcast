"""Admission failures must not strand slots or stop passive probe scheduling."""
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
import random

import pytest

import mesh_visibility as mv


@dataclass
class Timer:
    delay: float
    callback: Callable[[], None]
    cancelled: bool = False

    def cancel(self):
        self.cancelled = True


class Clock:
    def __init__(self):
        self.now = 0.0
        self.timers = []

    def monotonic(self):
        return self.now

    def call_later(self, delay, callback):
        timer = Timer(delay, callback)
        self.timers.append(timer)
        return timer

    def fire_probe(self):
        live = [t for t in self.timers if not t.cancelled]
        assert len(live) == 1
        timer = live[0]
        assert 0.8 * mv.PROBE_INTERVAL_S <= timer.delay <= 1.2 * mv.PROBE_INTERVAL_S
        self.now += timer.delay
        timer.callback()


def rig(prober, count=3):
    clock = Clock()

    def source():
        return [mv.Discovered(f"tv-{i}", "cast", "TV", clock.now,
                              probe=(f"127.0.0.{i+1}", 8009)) for i in range(count)]

    observer = mv.LocalObserver(clock=clock, rng=random.Random(7), source=source,
                                publish=lambda **_: None, prober=prober)
    return observer, clock


def test_repeated_pre_admission_errors_release_slot_and_rearm():
    submitted = []

    def probe(item, done):
        submitted.append(item.id)
        raise RuntimeError("submission failed")
    observer, clock = rig(probe)
    try:
        with pytest.raises(RuntimeError, match="submission failed"):
            observer._probe_round()
        for _ in range(3):
            assert not observer._probing
            assert not observer._edges and not observer._unreachable
            with pytest.raises(RuntimeError, match="submission failed"):
                clock.fire_probe()
        assert submitted == ["tv-0", "tv-1", "tv-2", "tv-0"]
        assert not observer._probing
    finally:
        observer.close()


def test_failed_admission_preserves_running_future_and_other_slot():
    submitted = []
    first = Future()
    assert first.set_running_or_notify_cancel()
    second = Future()

    def probe(item, done):
        submitted.append(item.id)
        if item.id == "tv-0":
            return first
        if item.id == "tv-1":
            raise RuntimeError("submission failed")
        return second
    observer, clock = rig(probe)
    try:
        with pytest.raises(RuntimeError, match="submission failed"):
            observer._probe_round()
        assert [a.future for a in observer._probing.values()] == [first]
        clock.fire_probe()
        assert submitted == ["tv-0", "tv-1", "tv-2"]
        assert {a.future for a in observer._probing.values()} == {first, second}
        clock.fire_probe()
        assert len(submitted) == 3
        assert not first.done()
        assert not observer._edges and not observer._unreachable
    finally:
        observer.close()


def test_stale_failure_callback_cannot_release_replacement_attempt():
    callbacks = []
    admitted = Future()

    def probe(item, done):
        callbacks.append(done)
        if len(callbacks) == 1:
            raise RuntimeError("submission failed")
        return admitted
    observer, clock = rig(probe, count=1)
    try:
        with pytest.raises(RuntimeError, match="submission failed"):
            observer._probe_round()
        clock.fire_probe()
        assert len(callbacks) == 2
        callbacks[0](None)
        assert [a.future for a in observer._probing.values()] == [admitted]
        clock.fire_probe()
        assert len(callbacks) == 2
    finally:
        observer.close()


def test_close_during_failed_submission_does_not_revive_timer():
    def probe(item, done):
        observer.close()
        raise RuntimeError("submission failed")
    observer, clock = rig(probe)
    with pytest.raises(RuntimeError, match="submission failed"):
        observer._probe_round()
    assert not observer._probing
    assert not [timer for timer in clock.timers if not timer.cancelled]
    observer._probe_round()
    assert not [timer for timer in clock.timers if not timer.cancelled]
