"""Scheduling, TTL states and failure paths of replica_manager with a scripted store (#3073)."""
from __future__ import annotations

from pathlib import Path
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import replica_manager as rm
import replica_store

ENTRY = {"content_key": "k1", "kind": "music", "title": "T"}
NOW = 1_000_000.0


class FakeStore:
    def __init__(self):
        self.rows, self.log, self.size, self.evictions = {}, [], 0, []

    def add(self, oid, **kw):
        self.rows[oid] = {"origin_id": oid, "name": oid, "last_seen_at": NOW, "last_synced_at": None,
                          "state": "stale", "epoch": "", "seq": 0, "backoff_until": 0.0,
                          "snapshot_active": False, "snapshot_cursor": None, **kw}

    def touch_origin(self, oid, name, now):
        self.log.append(("touch", oid, name, now))
        if oid in self.rows:
            self.rows[oid]["last_seen_at"] = now
        else:
            self.add(oid, last_seen_at=now)

    def origin(self, oid):
        row = self.rows.get(oid)
        return dict(row) if row else None

    def origins(self):
        return [dict(r) for r in self.rows.values()]

    def set_state(self, oid, state):
        self.rows[oid]["state"] = state

    def record_failure(self, oid, now):
        self.log.append(("fail", oid))
        self.rows[oid]["backoff_until"] = now + 60

    def delete_origin(self, oid):
        self.log.append(("delete", oid))
        self.rows.pop(oid, None)

    def reset_origin(self, oid):
        self.log.append(("reset", oid))
        self.rows[oid].update(epoch="", seq=0)

    def apply_snapshot_page(self, oid, epoch, entries, nxt, at_seq, now):
        self.log.append(("snap", oid, epoch, len(entries), nxt))
        self.rows[oid].update(epoch=epoch, seq=at_seq, snapshot_active=nxt is not None,
                              snapshot_cursor=nxt, last_synced_at=now if nxt is None else None)

    def apply_changes(self, oid, epoch, changes, to_seq, now):
        self.log.append(("chg", oid, len(changes), to_seq))
        self.rows[oid].update(epoch=epoch, seq=to_seq, last_synced_at=now)

    def db_bytes(self):
        return self.size

    def evict_least_recently_seen(self):
        self.evictions.append(1)
        self.size = 0 if len(self.evictions) >= 2 else self.size
        return "o" if self.size or len(self.evictions) < 3 else None


class Net:
    """fetch() stand-in: scripted (status, payload) per path, recording params."""

    def __init__(self):
        self.script = {"/mesh/library/changes": [], "/mesh/library/snapshot": []}
        self.calls = []

    def fetch(self, oid, path, params):
        self.calls.append((path, dict(params)))
        item = self.script[path].pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def snap(epoch="e1", nxt=None, at_seq=3, entries=(ENTRY,)):
    return 200, {"epoch": epoch, "at_seq": at_seq, "entries": list(entries), "next": nxt}


def chg(more=False, to=9, changes=({"op": "upsert", "entry": ENTRY},), epoch="e1"):
    return 200, {"epoch": epoch, "to": to, "changes": list(changes), "more": more}


@pytest.fixture
def env():
    clock = [NOW]
    store, net = FakeStore(), Net()
    sleeps, busy = [], [False]
    mgr = rm.ReplicaManager(store, net.fetch, clock=lambda: clock[0], busy=lambda: busy[0],
                            sleep=sleeps.append)
    return store, net, mgr, clock, sleeps, busy


# -- state machine ----------------------------------------------------------------

@pytest.mark.parametrize("unseen,synced_ago,expected", [
    (rm.HARD_TTL + 1, 0, "evicting"), (rm.HARD_TTL, 0, "offline"),
    (rm.OFFLINE_AFTER + 1, 0, "offline"), (rm.OFFLINE_AFTER, 0, "fresh"),
    (0, None, "stale"), (0, rm.SOFT_TTL + 1, "stale"), (0, rm.SOFT_TTL, "fresh")])
def test_state_of_boundaries(env, unseen, synced_ago, expected):
    _, _, mgr, *_ = env
    origin = {"origin_id": "o", "last_seen_at": NOW - unseen,
              "last_synced_at": None if synced_ago is None else NOW - synced_ago}
    assert mgr.state_of(origin, NOW) == expected


def test_advertised_generation_makes_replica_behind(env):
    _, _, mgr, *_ = env
    origin = {"origin_id": "o", "last_seen_at": NOW, "last_synced_at": NOW, "epoch": "e1", "seq": 4}
    assert mgr.state_of(origin, NOW) == "fresh"
    mgr.on_peer_seen("o", "Den", {"epoch": "e1", "seq": 4})
    assert mgr.state_of(origin, NOW) == "fresh"
    mgr.on_peer_seen("o", "Den", {"epoch": "e1", "seq": 5})
    assert mgr.state_of(origin, NOW) == "stale"
    mgr.on_peer_seen("o", "Den", {"epoch": "e2", "seq": 4})
    assert mgr.state_of(origin, NOW) == "stale"
    mgr.on_peer_seen("o", "Den", {})                       # empty generation keeps the old claim
    assert mgr._advertised["o"] == {"epoch": "e2", "seq": 4}
    assert mgr.store.log[0] == ("touch", "o", "Den", NOW)


# -- tick ---------------------------------------------------------------------------

def test_tick_evicts_unseen_updates_state_and_respects_backoff(env):
    store, net, mgr, clock, *_ = env
    store.add("gone", last_seen_at=NOW - rm.HARD_TTL - 5)
    store.add("away", last_seen_at=NOW - 100, last_synced_at=NOW, state="fresh")
    store.add("backoff", backoff_until=NOW + 10)
    store.add("due")
    mgr._advertised["gone"] = {"epoch": "x"}
    net.script["/mesh/library/snapshot"].append(snap())
    net.script["/mesh/library/changes"].append(chg())
    assert mgr.tick() == ["due"]
    assert "gone" not in store.rows and "gone" not in mgr._advertised
    assert store.rows["away"]["state"] == "offline"
    assert store.rows["backoff"]["state"] == "stale" and ("snap", "backoff", "e1", 1, None) not in store.log


def test_tick_does_not_resync_fresh_and_trims_database_until_nothing_left(env):
    store, _, mgr, *_ = env
    store.add("ok", last_synced_at=NOW, state="fresh")
    store.size = replica_store.MAX_DB_BYTES + 1
    assert mgr.tick() == [] and store.evictions == [1, 1]     # evicts until size drops
    store.size = replica_store.MAX_DB_BYTES + 1
    store.evictions = [1, 1]                                   # now the evictor reports empty
    assert mgr.tick() == []


def test_tick_stops_trimming_when_nothing_evictable(env):
    store, _, mgr, *_ = env
    store.size = replica_store.MAX_DB_BYTES + 1
    store.evict_least_recently_seen = lambda: None
    assert mgr.tick() == []


# -- sync ---------------------------------------------------------------------------

def test_sync_defers_when_busy_syncing_or_unknown(env):
    store, net, mgr, _, _, busy = env
    store.add("o")
    busy[0] = True
    assert mgr.sync("o") is False and net.calls == []
    busy[0] = False
    mgr._syncing.add("o")
    assert mgr.sync("o") is False
    mgr._syncing.clear()
    assert mgr.sync("missing") is False and mgr._syncing == set()


def test_full_sync_snapshot_then_changes_pages(env):
    store, net, mgr, *_ = env
    store.add("o")
    net.script["/mesh/library/snapshot"] += [snap(nxt="c1"), snap(nxt=None, at_seq=7)]
    net.script["/mesh/library/changes"] += [chg(more=True, to=8), chg(more=False, to=9)]
    assert mgr.sync("o") is True
    paths = [(p, tuple(sorted(a))) for p, a in net.calls]
    assert paths[0] == ("/mesh/library/snapshot", ("limit",))
    assert paths[1] == ("/mesh/library/snapshot", ("cursor", "limit")) and net.calls[1][1]["cursor"] == "c1"
    assert net.calls[2][1] == {"epoch": "e1", "since": 7, "limit": rm.PAGE}
    assert net.calls[3][1]["since"] == 8
    assert store.rows["o"]["seq"] == 9 and mgr._syncing == set() and mgr._snapshots == 0


def test_incremental_sync_skips_snapshot(env):
    store, net, mgr, *_ = env
    store.add("o", epoch="e1", seq=5)
    net.script["/mesh/library/changes"].append(chg(changes=({"op": "delete", "content_key": "k"},)))
    assert mgr.sync("o") is True and [c[0] for c in net.calls] == ["/mesh/library/changes"]


def test_resumes_an_interrupted_snapshot_from_its_cursor(env):
    store, net, mgr, *_ = env
    store.add("o", epoch="e1", snapshot_active=True, snapshot_cursor="resume")
    net.script["/mesh/library/snapshot"].append(snap())
    net.script["/mesh/library/changes"].append(chg())
    assert mgr.sync("o") is True and net.calls[0][1]["cursor"] == "resume"


def test_410_resets_and_resnapshots_then_retries_changes(env):
    store, net, mgr, *_ = env
    store.add("o", epoch="old", seq=2)
    net.script["/mesh/library/changes"] += [(410, {}), chg(epoch="e1")]
    net.script["/mesh/library/snapshot"].append(snap())
    assert mgr.sync("o") is True
    assert ("reset", "o") in store.log and store.rows["o"]["epoch"] == "e1"
    assert [c[0].rsplit("/", 1)[1] for c in net.calls] == ["changes", "snapshot", "changes"]


def test_410_followed_by_failed_snapshot_gives_up(env):
    store, net, mgr, *_ = env
    store.add("o", epoch="old")
    net.script["/mesh/library/changes"].append((410, {}))
    net.script["/mesh/library/snapshot"].append((500, {}))
    assert mgr.sync("o") is False and ("fail", "o") in store.log


@pytest.mark.parametrize("bad", [
    (500, {}), (200, "x"), (200, {"changes": "no", "epoch": "e", "to": 1}),
    (200, {"changes": [], "epoch": 1, "to": 1}), (200, {"changes": [], "epoch": "e", "to": "1"}),
    (200, {"changes": ["x"], "epoch": "e", "to": 1}),
    (200, {"changes": [{"op": "upsert", "entry": {"title": "x"}}], "epoch": "e", "to": 1}),
    (200, {"changes": [{"op": "delete"}], "epoch": "e", "to": 1}),
    (200, {"changes": [{"op": "frob"}], "epoch": "e", "to": 1})])
def test_malformed_changes_record_failure_without_applying(env, bad):
    store, net, mgr, *_ = env
    store.add("o", epoch="e1")
    net.script["/mesh/library/changes"].append(bad)
    assert mgr.sync("o") is False
    assert ("fail", "o") in store.log and not any(e[0] == "chg" for e in store.log)
    assert store.rows["o"]["backoff_until"] == NOW + 60


@pytest.mark.parametrize("bad", [
    (404, {}), (200, []), (200, {"epoch": 1, "at_seq": 1, "entries": []}),
    (200, {"epoch": "e", "at_seq": "1", "entries": []}),
    (200, {"epoch": "e", "at_seq": 1, "entries": "x"}),
    (200, {"epoch": "e", "at_seq": 1, "entries": [{"title": ""}]})])
def test_malformed_snapshot_records_failure_and_releases_slot(env, bad):
    store, net, mgr, *_ = env
    store.add("o")
    net.script["/mesh/library/snapshot"].append(bad)
    assert mgr.sync("o") is False and ("fail", "o") in store.log
    assert mgr._snapshots == 0 and mgr._syncing == set()


@pytest.mark.parametrize("exc", [OSError("down"), ValueError("v"), KeyError("k"), TypeError("t")])
def test_fetch_exceptions_become_failures(env, exc):
    store, net, mgr, *_ = env
    store.add("o", epoch="e1")
    net.script["/mesh/library/changes"].append(exc)
    assert mgr.sync("o") is False and ("fail", "o") in store.log and mgr._syncing == set()


def test_unexpected_exception_propagates_but_clears_in_flight_state(env):
    store, net, mgr, *_ = env
    store.add("o", epoch="e1")
    net.script["/mesh/library/changes"].append(RuntimeError("bug"))
    with pytest.raises(RuntimeError):
        mgr.sync("o")
    assert mgr._syncing == set()


def test_snapshot_concurrency_cap(env):
    store, net, mgr, *_ = env
    store.add("o")
    mgr._snapshots = rm.MAX_SNAPSHOTS
    assert mgr.sync("o") is False and net.calls == []
    assert mgr._snapshots == rm.MAX_SNAPSHOTS            # not decremented by a refused attempt


def test_busy_mid_sync_pauses_between_pages(env):
    store, net, mgr, _, _, busy = env
    store.add("o", epoch="e1")
    net.script["/mesh/library/changes"].append(chg(more=True))

    def become_busy(*a):
        busy[0] = True
    store.apply_changes = lambda *a: (FakeStore.apply_changes(store, *a), become_busy())[0]
    assert mgr.sync("o") is False and len(net.calls) == 1
    # same for snapshot paging
    store.add("p")
    busy[0] = False
    net.script["/mesh/library/snapshot"].append(snap(nxt="c"))
    store.apply_snapshot_page = lambda *a: (FakeStore.apply_snapshot_page(store, *a), become_busy())[0]
    assert mgr.sync("p") is False and mgr._snapshots == 0


def test_large_payload_is_throttled_to_bandwidth(env):
    store, net, mgr, _, sleeps, _ = env
    store.add("o", epoch="e1")
    big = [{"op": "upsert", "entry": {**ENTRY, "title": "x" * 400, "content_key": f"k{i}"}} for i in range(200)]
    net.script["/mesh/library/changes"].append(chg(changes=big))
    assert mgr.sync("o") is True
    assert len(sleeps) == 1 and sleeps[0] > 0.02
    store.add("q", epoch="e1")
    net.script["/mesh/library/changes"].append(chg())
    mgr.sync("q")
    assert len(sleeps) == 1                                  # small page: no sleep
    mgr.bandwidth = 0
    store.add("r", epoch="e1")
    net.script["/mesh/library/changes"].append(chg(changes=big))
    mgr.sync("r")
    assert len(sleeps) == 1                                  # unlimited: no sleep


# -- service ------------------------------------------------------------------------

def test_start_runs_ticks_survives_errors_and_stop_cancels(env):
    store, _, mgr, *_ = env
    ticked, done = [], threading.Event()

    def tick():
        ticked.append(1)
        if len(ticked) == 1:
            raise RuntimeError("transient")
        done.set()
        return []
    mgr.tick = tick
    mgr.start(interval=0.001)
    first_thread = mgr._thread
    mgr.start(interval=0.001)                    # already running: no second thread
    assert mgr._thread is first_thread
    assert done.wait(2)
    mgr.stop()
    assert not first_thread.is_alive() and mgr._scope.cancelled
    rm.ReplicaManager(store, lambda *a: None).stop()      # stop before start is a no-op
