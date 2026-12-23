"""#3513: ship waits fairly (bounded, host FIFO) for overlapping ship leases instead of exiting 3.

The wait only reads leases: it never edits, extends or releases another
agent's claim, and it fails with a reason naming every holder when the budget
runs out. Two concurrent ships on one file must take the lease in arrival order.
"""
from __future__ import annotations

import functools
import threading
import time
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_leases as L  # noqa: E402


def test_budget_default_override_clamp_and_disable():
    assert L.ship_wait_budget({}) == L.SHIP_WAIT_DEFAULT
    assert L.ship_wait_budget({"SC_SHIP_LEASE_WAIT": "90"}) == 90
    assert L.ship_wait_budget({"SC_SHIP_LEASE_WAIT": "0"}) == 0
    assert L.ship_wait_budget({"SC_SHIP_LEASE_WAIT": "-5"}) == 0
    assert L.ship_wait_budget({"SC_SHIP_LEASE_WAIT": "99999"}) == L.SHIP_WAIT_MAX
    assert L.ship_wait_budget({"SC_SHIP_LEASE_WAIT": "junk"}) == L.SHIP_WAIT_DEFAULT
    assert L.ship_wait_budget({"SC_SHIP_LEASE_WAIT": "nan"}) == L.SHIP_WAIT_DEFAULT


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.now += s


def test_waits_until_the_holder_releases_and_shows_holder_and_ttl():
    clock, said = FakeClock(), []
    feed = iter([["#7 (agent-x) holds src/a.py; frees in at most ~3 min"]] * 3 + [[]])
    ok = L.wait_for_leases(lambda: next(feed), budget=600, files={"src/a.py"}, poll=20,
                           sleep=clock.sleep, clock=clock, say=said.append)
    assert ok and clock.now == 60
    text = "\n".join(said)
    assert "agent-x" in text and "frees in at most ~3 min" in text and "never taking them over" in text
    assert text.count("agent-x") == 1  # unchanged holder lines are not repeated every poll


def test_gives_up_clearly_when_the_budget_runs_out():
    clock, said = FakeClock(), []
    ok = L.wait_for_leases(lambda: ["#7 (agent-x) holds src/a.py; frees in at most ~9 min"], budget=50,
                           files={"src/a.py"}, poll=20, sleep=clock.sleep, clock=clock, say=said.append)
    assert not ok and clock.now == 50
    assert "gave up after 50s" in said[-2] and "agent-x" in said[-1]


def test_free_files_pass_without_waiting():
    clock = FakeClock()
    assert L.wait_for_leases(lambda: [], budget=600, files={"src/a.py"}, sleep=clock.sleep, clock=clock)
    assert clock.now == 0


def test_queue_is_fifo_per_file_and_prunes_dead_or_stale_waiters(tmp_path):
    alive = {"dead": False}
    q = L.ShipQueue(tmp_path / "q.json", alive=lambda pid, started=None: alive["dead"] is False)
    assert q.join("a", 1, ["src/x.py"]) == 1
    assert q.join("b", 2, ["src/x.py", "src/y.py"]) == 2
    assert q.join("c", 3, ["src/z.py"]) == 3
    assert q.join("a", 1, ["src/x.py"]) == 1  # rejoining keeps the original place
    assert [e["agent"] for e in q.ahead("b", {"src/x.py", "src/y.py"})] == ["a"]
    assert q.ahead("a", {"src/x.py"}) == []
    assert q.ahead("c", {"src/z.py"}) == []  # disjoint files never queue behind each other
    q.leave("a")
    assert q.ahead("b", {"src/x.py"}) == []
    alive["dead"] = True  # a crashed waiter never blocks the line
    q2 = L.ShipQueue(tmp_path / "q2.json", alive=lambda pid, started=None: False)
    q2.join("ghost", 9, ["src/x.py"])
    assert q2.ahead("b", {"src/x.py"}) == []
    stale = L.ShipQueue(tmp_path / "q3.json", alive=lambda pid, started=None: True,
                        clock=lambda: time.time() - L.QUEUE_STALE - 1)
    stale.join("old", 9, ["src/x.py"])
    assert L.ShipQueue(tmp_path / "q3.json").ahead("b", {"src/x.py"}) == []


def test_corrupt_queue_file_degrades_to_an_empty_queue(tmp_path):
    path = tmp_path / "q.json"
    path.write_text("{not json", encoding="utf-8")
    q = L.ShipQueue(path)
    assert q.ahead("a", {"src/x.py"}) == []
    assert q.join("a", 1, ["src/x.py"]) == 1


class Board:
    """Shared lease board: the only way to hold or drop a lease is your own acquire/release."""

    def __init__(self):
        self.lock = threading.Lock()
        self.held: dict[str, str] = {}
        self.order: list[str] = []
        self.foreign_writes: list[tuple] = []

    def blockers(self, me, files):
        with self.lock:
            return [f"#0 ({who}) holds {f}; frees in at most ~1 min"
                    for f, who in sorted(self.held.items()) if f in files and who != me]

    def acquire(self, me, files):
        with self.lock:
            if any(self.held.get(f, me) != me for f in files):
                return False
            for f in files:
                self.held[f] = me
            self.order.append(me)
            return True

    def release(self, me):
        with self.lock:
            for f, who in list(self.held.items()):
                if who == me:
                    del self.held[f]


def ship(board, queue, me, issue, files, budget, results, hold=0.15):
    """Model ship: bounded FIFO wait, take own lease (retry like ShipLease.begin), leave queue, hold, release."""
    ok = L.wait_for_leases(lambda: board.blockers(me, files), budget=budget, files=files, agent=me,
                           issue=issue, queue=queue, poll=0.02, say=lambda *_: None)
    if ok:
        deadline = time.monotonic() + budget
        while not board.acquire(me, files):
            if time.monotonic() > deadline:
                ok = False
                break
            time.sleep(0.01)
    queue.leave(me)
    results[me] = ok
    if ok:
        time.sleep(hold)
        board.release(me)


def test_two_concurrent_ships_on_the_same_file_take_the_lease_in_arrival_order(tmp_path):
    board, results = Board(), {}
    queue = L.ShipQueue(tmp_path / "sc-ship-queue.json")
    files = {"src/headless_portal.py"}
    assert board.acquire("agent-holder", files)  # a third ship already holds the file
    first = threading.Thread(target=ship, args=(board, queue, "agent-a", 1, files, 10, results))
    second = threading.Thread(target=ship, args=(board, queue, "agent-b", 2, files, 10, results))
    first.start()
    end = time.monotonic() + 5
    while not queue.ahead("agent-b", files) and time.monotonic() < end:
        time.sleep(0.01)  # agent-a is queued before agent-b arrives
    second.start()
    time.sleep(0.2)
    assert board.order == ["agent-holder"]  # both wait; neither steals the held lease
    board.release("agent-holder")
    first.join(10)
    second.join(10)
    assert results == {"agent-a": True, "agent-b": True}
    assert board.order == ["agent-holder", "agent-a", "agent-b"]
    assert board.held == {}
    assert queue.ahead("anyone", files) == []


def test_a_concurrent_ship_that_runs_out_of_budget_fails_and_frees_its_place(tmp_path):
    board, results = Board(), {}
    queue = L.ShipQueue(tmp_path / "sc-ship-queue.json")
    files = {"src/x.py"}
    assert board.acquire("agent-holder", files)
    waiter = threading.Thread(target=ship, args=(board, queue, "agent-a", 1, files, 0.3, results))
    waiter.start()
    waiter.join(10)
    assert results == {"agent-a": False}
    assert board.held == {"src/x.py": "agent-holder"}  # the holder's lease is untouched
    assert queue.ahead("agent-b", files) == []


def test_ship_wiring_waits_on_other_tickets_only_and_reads_without_writing(monkeypatch, tmp_path, capsys):
    import agent
    from test_agent_leases import claim
    from test_agent_coordination import NOW

    feeds = [[claim(1, 7, "agent-x", ["src/a.py"], "ship", 8), claim(2, 5, "agent-old", ["src/a.py"], "ship", 8)],
             [claim(2, 5, "agent-old", ["src/a.py"], "ship", 8)]]
    monkeypatch.setenv("SC_SHIP_LEASE_WAIT", "60")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    monkeypatch.setattr(agent, "agent_id", lambda: "agent-me")
    monkeypatch.setattr(agent, "recent_comments", lambda: feeds.pop(0) if len(feeds) > 1 else feeds[0])
    monkeypatch.setattr(agent, "ship_queue", lambda: L.ShipQueue(tmp_path / "q.json"))
    for name in ("cmd_claim", "cmd_heartbeat", "release"):
        monkeypatch.setattr(agent, name, lambda *a, **k: (_ for _ in ()).throw(AssertionError("wrote a lease")))
    # No real poll: hand wait_for_leases a no-op sleep (its default binds time.sleep at def time),
    # never patch the global time.sleep, which would busy-spin every other thread in the run.
    monkeypatch.setattr(L, "wait_for_leases", functools.partial(L.wait_for_leases, sleep=lambda s: None))
    # The same-ticket rival (#5) is left to ensure_live_task_claim; only #7 is waited on.
    assert agent.wait_for_ship_leases({"issue": 5}, {"src/a.py"})
    out = capsys.readouterr().out
    assert "#7 (agent-x) holds src/a.py" in out and "agent-old" not in out
    monkeypatch.setenv("SC_SHIP_LEASE_WAIT", "0")
    feeds[:] = [[claim(1, 7, "agent-x", ["src/a.py"], "ship", 8)]]
    assert agent.wait_for_ship_leases({"issue": 5}, {"src/a.py"})  # 0 restores the immediate claim check


def test_unchanged_blockers_back_off_to_the_cap_and_a_change_resets_it():
    """Every poll is a claim-feed read from the shared 5,000/hr pool (#6931)."""
    clock, sleeps = FakeClock(), []

    def sleep(seconds):
        sleeps.append(seconds)
        clock.sleep(seconds)

    held = ["#7 (agent-x) holds src/a.py; frees in at most ~9 min"]
    other = ["#8 (agent-y) holds src/a.py; frees in at most ~9 min"]
    polls = []

    def blockers():
        polls.append(clock.now)
        return other if len(polls) == 7 else held

    ok = L.wait_for_leases(blockers, budget=600, files={"src/a.py"}, poll=20, max_poll=60,
                           sleep=sleep, clock=clock, say=lambda *_: None)
    assert not ok
    assert sleeps[:2] == [20, 30] and max(sleeps) == 60 and sleeps[2] == 45
    assert sleeps[6] == 20  # a different blocker set is news: poll promptly again
    assert len(polls) < 600 / 20  # fewer reads than the fixed 20 s cadence
    assert sum(sleeps) == 600  # still bounded by the budget; nothing is taken over


def test_default_cadence_is_unchanged_without_max_poll():
    clock, sleeps = FakeClock(), []
    L.wait_for_leases(lambda: ["#7 (agent-x) holds src/a.py; frees in at most ~9 min"], budget=100,
                      files={"src/a.py"}, poll=20, sleep=lambda s: (sleeps.append(s), clock.sleep(s)),
                      clock=clock, say=lambda *_: None)
    assert sleeps == [20] * 5
