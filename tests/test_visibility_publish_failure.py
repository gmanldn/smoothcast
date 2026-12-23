"""A failed visibility publication must remain retryable on the normal cadence."""
from dataclasses import dataclass
import random

import pytest

import mesh_visibility as mv


@dataclass
class Timer:
    delay: float
    callback: object
    cancelled: bool = False

    def cancel(self):
        self.cancelled = True


class Clock:
    def __init__(self):
        self.timers = []

    def call_later(self, delay, callback):
        timer = Timer(delay, callback)
        self.timers.append(timer)
        return timer

    def live(self):
        return [timer for timer in self.timers if not timer.cancelled]


def rig(monkeypatch, publish, prober=None):
    clock = Clock()
    observer = mv.LocalObserver(clock=clock, rng=random.Random(7), source=lambda: (),
                                publish=publish, prober=prober)
    # Inject stable sections at the publication boundary, not a fake publisher success.
    sections = {"targets": ("first",), "edges": ()}
    monkeypatch.setattr(observer, "observations", lambda: sections["targets"], raising=False)
    monkeypatch.setattr(observer, "edges", lambda: sections["edges"], raising=False)
    return observer, clock, sections


def test_failed_publication_is_not_memoized(monkeypatch):
    accepted = []
    fail = True

    def publish(**sections):
        if fail:
            raise RuntimeError("publication failed")
        accepted.append(sections)

    observer, _, sections = rig(monkeypatch, publish)
    with pytest.raises(RuntimeError, match="publication failed"):
        observer.refresh()
    assert observer.refreshes == 0
    assert accepted == []
    fail = False
    assert observer.refresh() is True
    assert accepted == [sections]
    assert observer.refreshes == 1
    assert observer.refresh() is False
    assert accepted == [sections]


def test_periodic_failure_rearms_and_retries_same_snapshot(monkeypatch):
    accepted = []
    fail = False

    def publish(**sections):
        if fail:
            raise RuntimeError("publication failed")
        accepted.append(sections)

    observer, clock, sections = rig(monkeypatch, publish)
    observer.start()
    sections["targets"] = ("second",)
    fail = True
    with pytest.raises(RuntimeError, match="publication failed"):
        clock.live()[0].callback()
    assert len(clock.live()) == 1
    assert len(accepted) == 1
    fail = False
    clock.live()[0].callback()
    assert accepted[-1] == sections
    assert len(accepted) == 2
    assert len(clock.live()) == 1
    clock.live()[0].callback()
    assert len(accepted) == 2
    assert len(clock.live()) == 1
    observer.close()
    assert clock.live() == []


def test_source_exception_preserves_refresh_and_repairs_probe_cadence(monkeypatch):
    observer, clock, _ = rig(monkeypatch, lambda **_: None, prober=lambda *_: None)
    observer.start()
    observer._probe_timer.cancel()
    observer._probe_timer = None

    def fail():
        raise RuntimeError("source failed")

    monkeypatch.setattr(observer, "observations", fail)
    with pytest.raises(RuntimeError, match="source failed"):
        clock.live()[0].callback()
    assert len(clock.live()) == 2
    assert observer._tick_timer in clock.live()
    assert observer._probe_timer in clock.live()
    observer.close()
    assert clock.live() == []


def test_close_during_publication_does_not_revive_timers(monkeypatch):
    def publish(**sections):
        if sections["targets"] == ("second",):
            observer.close()
            raise RuntimeError("publication failed")

    observer, clock, sections = rig(monkeypatch, publish)
    observer.start()
    sections["targets"] = ("second",)
    with pytest.raises(RuntimeError, match="publication failed"):
        clock.live()[0].callback()
    assert clock.live() == []
    assert observer.refreshes == 1
    assert observer.refresh() is False
