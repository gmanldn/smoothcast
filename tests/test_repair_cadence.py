"""Replication repair exceptions must not lose the normal anti-entropy cadence."""
from dataclasses import dataclass
from types import SimpleNamespace
import random

import pytest

from mesh_sync import Replicator


@dataclass
class Timer:
    delay: float
    callback: object
    cancelled: bool = False

    def cancel(self):
        self.cancelled = True


def rig():
    rep = Replicator.__new__(Replicator)
    rep.config = SimpleNamespace(repair_s=(8.0, 12.0))
    rep._rng = random.Random(7)
    rep._clock = SimpleNamespace(monotonic=lambda: 10.0)
    rep._closed = False
    rep._started = False
    rep._repair_timer = rep._push_timer = None
    rep._links = {}
    rep.agreements = {}
    rep._membership = SimpleNamespace(members=lambda: [])
    rep.refresh_incarnation = lambda: None
    timers = []

    def schedule(delay, callback):
        timer = Timer(delay, callback)
        timers.append(timer)
        return timer

    rep._schedule_repair_timer = schedule
    return rep, timers


def fire(rep):
    timer = rep._repair_timer
    assert timer is not None and not timer.cancelled
    assert 8.0 <= timer.delay <= 12.0
    timer.cancelled = True  # the clock consumes the one-shot handle
    timer.callback()


def test_incarnation_failure_rearms_and_later_recovers():
    rep, timers = rig()
    rep._schedule_repair()
    calls = []

    def refresh():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError('incarnation failed')

    rep.refresh_incarnation = refresh
    with pytest.raises(RuntimeError, match='incarnation failed'):
        fire(rep)
    assert len(timers) == 2
    assert rep._repair_timer is timers[-1]
    fire(rep)
    assert calls == [1, 1]
    assert len(timers) == 3
    assert [t for t in timers if not t.cancelled] == [rep._repair_timer]


def test_due_link_failure_rearms_without_losing_pending_work():
    rep, timers = rig()
    link = SimpleNamespace(node_id='peer', inflight=False, timer=None,
                           want_sync=True, want_push=False, next_ok=0)
    rep._links[link.node_id] = link
    calls = []

    def pump(candidate):
        calls.append(candidate)
        if len(calls) == 1:
            raise RuntimeError('pump failed')
        candidate.want_sync = False

    rep._pump = pump
    rep._schedule_repair()
    with pytest.raises(RuntimeError, match='pump failed'):
        fire(rep)
    assert link.want_sync
    fire(rep)
    assert calls == [link, link]
    assert not link.want_sync
    assert len(timers) == 3


@pytest.mark.parametrize('fails', [False, True])
def test_close_during_repair_never_rearms(fails):
    rep, timers = rig()
    rep._schedule_repair()

    def refresh():
        rep.close()
        if fails:
            raise RuntimeError('closed')

    rep.refresh_incarnation = refresh
    if fails:
        with pytest.raises(RuntimeError, match='closed'):
            fire(rep)
    else:
        fire(rep)
    assert rep._closed
    assert rep._repair_timer is None
    assert len(timers) == 1


def test_close_during_incarnation_refresh_skips_peer_selection():
    rep, _ = rig()
    rep._schedule_repair()
    rep.refresh_incarnation = rep.close
    reads = []
    rep._membership.members = lambda: reads.append(True) or []
    fire(rep)
    assert reads == []
    assert rep._repair_timer is None


def test_close_during_due_link_pump_skips_remaining_work():
    rep, _ = rig()
    for node_id in ('a', 'b'):
        rep._links[node_id] = SimpleNamespace(node_id=node_id, inflight=False, timer=None,
                                             want_sync=True, want_push=False, next_ok=0)
    calls = []

    def pump(link):
        calls.append(link.node_id)
        rep.close()

    rep._pump = pump
    rep._schedule_repair()
    fire(rep)
    assert calls == ['a']
    assert rep._repair_timer is None
