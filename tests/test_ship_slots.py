"""Host-wide ship slot limiter: fake clock, no real sleeping, no git."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import process_budget as pb  # noqa: E402
import ship_slots as ss  # noqa: E402


class Clock:
    def __init__(self, on_sleep=None):
        self.now, self.on_sleep, self.sleeps = 0.0, on_sleep, 0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(seconds, 0.01)
        self.sleeps += 1
        if self.on_sleep:
            self.on_sleep(self)


def take(tmp_path, clock=None, lines=None, **kw):
    clock = clock or Clock()
    kw.setdefault("slots", 3)
    kw.setdefault("wait", 1200)
    return ss.acquire(root=tmp_path, clock=clock, sleep=clock.sleep,
                      say=(lines.append if lines is not None else (lambda _l: None)), **kw)


def test_cap_three_then_fourth_times_out_unverified(tmp_path):
    held = [take(tmp_path) for _ in range(3)]
    lines, clock = [], Clock()
    with pytest.raises(pb.BudgetWaitExceeded, match="ship queue timeout: UNVERIFIED"):
        take(tmp_path, clock, lines, wait=100)
    assert 100 <= clock.now < 101
    for p in held:
        p.release()
    take(tmp_path).release()


def test_status_line_cadence_and_position(tmp_path):
    held = [take(tmp_path) for _ in range(3)]
    lines = []
    with pytest.raises(pb.BudgetWaitExceeded):
        take(tmp_path, Clock(), lines, wait=60)
    assert 4 <= len(lines) <= 5  # t=0,15,30,45,(60)
    assert lines[0] == "ship queued: position 1 of 1, waiting for a slot"
    for p in held:
        p.release()


def test_fifo_order(tmp_path):
    root = ss.ship_root(tmp_path)
    root.mkdir(parents=True)
    earlier = pb._Ticket(root)  # queued first, not yet served
    with pytest.raises(pb.BudgetWaitExceeded):  # a slot is free, but a later arrival may not overtake
        take(tmp_path, wait=3)
    earlier.drop()
    take(tmp_path).release()


def test_ship_wiring_dry_run_free_and_timeout_exit(tmp_path, monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import agent
    import types
    monkeypatch.setattr(agent, "_cmd_ship", lambda a: 0)
    monkeypatch.setenv("SMOOTHCAST_PROCESS_BUDGET_DIR", str(tmp_path))
    monkeypatch.delenv(ss.HELD_ENV, raising=False)
    monkeypatch.setenv("SMOOTHCAST_SHIP_SLOTS", "1")
    monkeypatch.setenv("SMOOTHCAST_SHIP_WAIT", "0.2")
    held = take(tmp_path, slots=1)
    assert agent.cmd_ship(types.SimpleNamespace(dry_run=True)) == 0
    assert agent.cmd_ship(types.SimpleNamespace(dry_run=False)) == 4  # "ship queue timeout: UNVERIFIED"
    held.release()
    assert agent.cmd_ship(types.SimpleNamespace(dry_run=False)) == 0


def test_urgent_jumps_waiters(tmp_path):
    held = take(tmp_path, slots=1)
    root = ss.ship_root(tmp_path)
    got = []

    def release_then_race(clock):
        if held.indices:
            held.release()
            held._handles = []

    waiter = ss.pb._Ticket(root)  # an ordinary ship already queued ahead
    permit = take(tmp_path, Clock(release_then_race), slots=1, urgent=True)
    got.append(permit)
    assert permit.indices == (0,)
    permit.release()
    # the queued ordinary waiter was not served first; it is still at the head afterwards
    assert waiter.is_head(root)
    waiter.drop()


def test_ordinary_waiter_stands_aside_for_live_urgent(tmp_path):
    root = ss.ship_root(tmp_path)
    root.mkdir(parents=True)
    marker = root / "urgent-00000000000000000001-1-000001"
    handle = open(marker, "a+b")
    assert pb._try_lock(handle)
    with pytest.raises(pb.BudgetWaitExceeded):
        take(tmp_path, wait=2)  # free slots exist but an urgent ship is waiting
    pb._unlock(handle)
    take(tmp_path).release()  # dead urgent marker is reaped


def test_stale_holder_recovered(tmp_path):
    root = ss.ship_root(tmp_path)
    root.mkdir(parents=True)
    (root / "slot-0.lock").write_text("999999")  # holder pid long dead: no kernel lock remains
    (root / "q-00000000000000000001-999999-000001").write_text("")  # dead waiter's ticket
    permit = take(tmp_path, slots=1)
    assert permit.indices == (0,)
    permit.release()


def test_env_tunables(monkeypatch):
    monkeypatch.delenv("SMOOTHCAST_SHIP_SLOTS", raising=False)
    assert ss.slot_count() == 3 and ss.wait_seconds() == 1200
    monkeypatch.setenv("SMOOTHCAST_SHIP_SLOTS", "2")
    assert ss.slot_count() == 2
    monkeypatch.setenv("SMOOTHCAST_SHIP_SLOTS", "junk")
    assert ss.slot_count() == 3
    monkeypatch.setenv("SMOOTHCAST_SHIP_URGENT", "1")
    assert ss.urgent_requested()
    monkeypatch.setenv("SMOOTHCAST_SHIP_URGENT", "0")
    assert not ss.urgent_requested() and ss.urgent_requested(True)


def test_windows_path_without_fcntl(tmp_path, monkeypatch):
    held = set()

    class FakeMsvcrt:
        LK_NBLCK, LK_UNLCK = 2, 0

        def locking(self, fd, mode, n):
            import os
            key = os.fstat(fd).st_ino
            if mode == self.LK_NBLCK:
                if key in held:
                    raise OSError("locked")
                held.add(key)
            else:
                held.discard(key)

    monkeypatch.setattr(pb, "fcntl", None)
    monkeypatch.setattr(pb, "msvcrt", FakeMsvcrt(), raising=False)
    a, b = take(tmp_path, slots=2), take(tmp_path, slots=2)
    assert {a.index, b.index} == {0, 1}
    with pytest.raises(pb.BudgetWaitExceeded):
        take(tmp_path, slots=2, wait=1)
    a.release()
    c = take(tmp_path, slots=2)
    assert c.index == 0
    b.release()
    c.release()


def lease_wait(monkeypatch, tmp_path, blockers, *, budget=600, sleep=lambda s: None):
    """Run the real ``cmd_ship`` around a lease wait on a private one-slot pool."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import types
    import agent
    import agent_leases as L
    monkeypatch.setenv("SMOOTHCAST_PROCESS_BUDGET_DIR", str(tmp_path))
    monkeypatch.setenv("SMOOTHCAST_SHIP_SLOTS", "1")
    monkeypatch.delenv(agent.ship_slots.HELD_ENV, raising=False)
    seen = {}

    def fake_ship(a):
        seen["ok"] = L.wait_for_leases(blockers, budget=budget, files={"src/a.py"}, sleep=sleep,
                                       say=lambda *_: None, slot=agent.ship_slots.current())
        seen["held"] = not slot_free(tmp_path)
        return 0

    monkeypatch.setattr(agent, "_cmd_ship", fake_ship)
    assert agent.cmd_ship(types.SimpleNamespace(dry_run=False)) == 0
    assert slot_free(tmp_path) and agent.ship_slots.current() is None
    return seen


def slot_free(tmp_path):
    try:
        take(tmp_path, slots=1, wait=0.001, urgent=True).release()
    except pb.BudgetWaitExceeded:
        return False
    return True


def test_lease_wait_frees_the_slot_and_takes_it_back(monkeypatch, tmp_path):
    during = []

    def sleep(_s):  # another ship gets the only slot, through the ordinary queue
        other = take(tmp_path, slots=1, wait=1)
        during.append(True)
        other.release()

    feed = iter([["#7 holds src/a.py"], [], []])
    assert lease_wait(monkeypatch, tmp_path, lambda: next(feed), sleep=sleep) == {"ok": True, "held": True}
    assert during == [True]


def test_unblocked_ship_keeps_its_slot(monkeypatch, tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import agent
    calls, real = [], agent.ship_slots.Slot.release
    monkeypatch.setattr(agent.ship_slots.Slot, "release", lambda self: (calls.append(1), real(self)))
    assert lease_wait(monkeypatch, tmp_path, lambda: []) == {"ok": True, "held": True}
    assert calls == [1]  # only the final release


def test_exhausted_lease_budget_leaves_the_slot_free(monkeypatch, tmp_path):
    seen = lease_wait(monkeypatch, tmp_path, lambda: ["#7 holds src/a.py"], budget=0.01)
    assert seen == {"ok": False, "held": False}


def test_lease_reappearing_during_the_slot_queue_is_waited_for_again(monkeypatch, tmp_path):
    feed = iter([["#7 holds src/a.py"], [], ["#8 holds src/a.py"], [], []])
    assert lease_wait(monkeypatch, tmp_path, lambda: next(feed)) == {"ok": True, "held": True}
    assert next(feed, None) is None


def test_returning_ship_queues_ahead_of_later_arrivals(tmp_path):
    slot = ss.Slot(root=tmp_path, slots=1, wait=2, say=lambda _l: None)
    slot.take()
    slot.release()
    later = pb._Ticket(ss.ship_root(tmp_path))  # arrived after the first ship did
    slot.take()
    assert slot.permit is not None
    slot.release()
    later.drop()


def test_suite_never_queues_on_the_host_ship_pool(monkeypatch):
    """#9478: an agent test calling cmd_ship must not wait on, or occupy, a real ship slot."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from ci import ship_slots

    monkeypatch.delenv("SMOOTHCAST_PROCESS_BUDGET_DIR", raising=False)
    assert ship_slots.ship_root() != ship_slots.pb.default_root() / "ship"
