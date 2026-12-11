import random

import pytest

from room_store import ADD, CLEAR, MOVE, REMOVE, Command, Replica, RoomStore, replay
from gui_source import main_window_methods, requires_gui_modules


def add(store, key, item, **kw):
    return store.submit(Command(ADD, key, item, title=item.upper(), **kw))


def test_commands_emit_ordered_events_and_replay_to_the_same_queue():
    s = RoomStore()
    for n, item in enumerate("abc", 1):
        add(s, f"k{n}", item)
    s.submit(Command(MOVE, "k4", "c", index=0))
    s.submit(Command(REMOVE, "k5", "b"))
    assert [e.seq for e in s.events] == [1, 2, 3, 4, 5]
    assert [i for i, _ in s.queue] == ["c", "a"]
    assert replay(s.events) == s.queue


def test_snapshot_is_immutable_and_revision_is_from_same_event_prefix():
    s = RoomStore()
    add(s, "k1", "a")
    before = s.snapshot()
    add(s, "k2", "b")
    assert before.items == (("a", "A"),)
    assert before.revision == 1
    after = s.snapshot()
    assert after.items == (("a", "A"), ("b", "B"))
    assert after.revision == 2


def test_retry_with_same_key_is_idempotent():
    s = RoomStore()
    first = add(s, "k1", "a")
    again = add(s, "k1", "a")
    assert again.duplicate and again.event == first.event
    assert s.revision == 1


def test_stale_revision_fence_rejects_without_effect():
    s = RoomStore()
    add(s, "k1", "a")
    res = s.submit(Command(ADD, "k2", "b", base_revision=0))
    assert not res.ok and res.reason == "stale_revision" and s.revision == 1
    assert s.submit(Command(ADD, "k3", "b", base_revision=1)).ok


def test_rejects_duplicates_and_unknown_items():
    s = RoomStore()
    add(s, "k1", "a")
    assert add(s, "k2", "a").reason == "duplicate_item"
    assert s.submit(Command(REMOVE, "k3", "zzz")).reason == "unknown_item"
    assert s.submit(Command("explode", "k4")).reason == "unknown_command"


def test_random_retried_edits_never_duplicate_or_lose_items():
    rng = random.Random(7)
    s = RoomStore()
    live = set()
    for n in range(300):
        item = f"i{rng.randrange(12)}"
        key = f"k{n}"
        cmd = (Command(REMOVE, key, item) if item in live and rng.random() < 0.5
               else Command(ADD, key, item, title=item))
        for _ in range(rng.choice((1, 1, 2, 3))):      # retries and reordered duplicates
            s.submit(cmd)
        if cmd.kind == ADD and item not in live:
            live.add(item)
        elif cmd.kind == REMOVE:
            live.discard(item)
    ids = [i for i, _ in s.queue]
    assert len(ids) == len(set(ids)) and set(ids) == live
    assert replay(s.events) == s.queue
    s.submit(Command(CLEAR, "kc"))
    assert s.queue == []


def test_replica_rejoin_catches_up_and_ignores_duplicates_and_refuses_gaps():
    s = RoomStore()
    for n, item in enumerate("abc", 1):
        add(s, f"k{n}", item)
    r = Replica()
    assert r.ingest(s.events[:1])
    assert not r.ingest(s.events[2:])            # gap: seq 3 without 2
    assert r.revision == 1
    assert r.ingest(s.events_since(r.revision)) and r.ingest(s.events)   # replay of old events is harmless
    assert r.queue == s.queue and r.revision == 3


hypothesis = pytest.importorskip("hypothesis")
from hypothesis import HealthCheck, given, settings, strategies as st  # noqa: E402

# Reads only surviving engine modules: verified under SMOOTHCAST_GUI_ABSENT=doomed.
pytestmark = requires_gui_modules()

_cmd = st.tuples(st.sampled_from([ADD, REMOVE, MOVE, CLEAR]), st.sampled_from("abcde"), st.integers(-1, 6),
                 st.one_of(st.none(), st.integers(0, 12)))


@settings(max_examples=150, deadline=None, derandomize=True, suppress_health_check=[HealthCheck.too_slow])
@given(ops=st.lists(_cmd, max_size=40), dupes=st.lists(st.integers(0, 39), max_size=20), cut=st.integers(0, 40))
def test_any_command_sequence_with_retries_and_rejoin_converges_without_duplicates(ops, dupes, cut):
    s = RoomStore()
    cmds = [Command(k, f"key{n}", item, title=item, index=i, base_revision=None) for n, (k, item, i, _b) in enumerate(ops)]
    live = Replica()
    stale = Replica()
    for n, cmd in enumerate(cmds):
        s.submit(cmd)
        live.ingest(s.events_since(live.revision))
        if n == cut:
            stale.ingest(s.events)               # a client that disconnects here
    for n in dupes:                               # late retries of earlier commands change nothing
        if n < len(cmds):
            before = (s.revision, s.queue)
            s.submit(cmds[n])
            assert (s.revision, s.queue) == before
    stale.ingest(s.events_since(stale.revision))  # rejoin
    ids = [i for i, _ in s.queue]
    assert len(ids) == len(set(ids))
    assert live.queue == stale.queue == s.queue == replay(s.events)


def test_a_rejected_key_stays_rejected_even_after_the_state_changes():
    s = RoomStore()
    add(s, "k1", "a")
    assert add(s, "dup", "a").reason == "duplicate_item"
    s.submit(Command(REMOVE, "k2", "a"))
    again = add(s, "dup", "a")                    # the old rejected intent must not now succeed
    assert not again.ok and again.duplicate and again.reason == "duplicate_item"
    assert s.queue == []
    assert add(s, "fresh", "a").ok                # a new intent uses a new key


def test_session_recovery_uses_the_room_queue_command():
    # Recovery is an adapter operation, but the resumed file must enter the
    # same event log as queue and portal commands.
    from ast_lint import calls, parse_method, strings

    tree = parse_method(main_window_methods()["_adopt_session"])
    assert calls(tree, "self._room_service.submit_queue")
    assert "add" in strings(tree)
    assert not calls(tree, "self.queue.append")  # never bypass the room event log


def test_headless_bulk_queue_edits_preserve_order_and_revision_fence():
    import room_service

    room = room_service.RoomService()
    for path in ("a", "b", "c", "d", "e"):
        assert room.command({"kind": "add", "key": "add-" + path, "item": path})["ok"]
    revision = room.queue_revision()
    assert not room.submit_queue("stale", "remove_many", ["a", "b"],
                                 expected_revision=revision - 1)
    assert not room.submit_queue("missing", "remove_many", ["a", "missing"],
                                 expected_revision=revision)
    assert room.queue_revision() == revision
    events = room.submit_queue("move", "move_many", ["b", "d"], "earlier",
                               expected_revision=revision)
    assert len(events) == 2
    assert [row["item"] for row in room.snapshot()["queue"]["items"]] == ["b", "a", "d", "c", "e"]
    revision = room.queue_revision()
    assert not room.submit_queue("move", "move_many", ["b", "d"], "later",
                                 expected_revision=revision)
    assert room.submit_queue("back", "move_many", ["b", "d"], "later",
                             expected_revision=revision)
    assert [row["item"] for row in room.snapshot()["queue"]["items"]] == ["a", "b", "c", "d", "e"]
    assert room.submit_queue("remove", "remove_many", ["b", "d"],
                             expected_revision=room.queue_revision())
    assert [row["item"] for row in room.snapshot()["queue"]["items"]] == ["a", "c", "e"]


def _churn(store, rounds):
    for i in range(rounds):
        assert store.submit(Command(ADD, f"a{i}", f"i{i}", "t")).ok
        assert store.submit(Command(REMOVE, f"r{i}", f"i{i}")).ok


def test_command_cost_does_not_grow_with_event_history(monkeypatch):
    """A command folds only new events; it never replays the whole history (#5970)."""
    import room_store
    store = RoomStore()
    _churn(store, 300)
    calls = []
    real = room_store.apply
    monkeypatch.setattr(room_store, "apply", lambda q, e, *rest: calls.append(e.seq) or real(q, e, *rest))
    assert store.submit(Command(ADD, "new", "keep", "t")).ok
    assert store.snapshot().items == (("keep", "t"),) and store.snapshot().revision == 601
    assert len(calls) <= 3, f"replayed {len(calls)} events"


def test_incremental_queue_matches_full_replay_and_survives_event_list_replacement():
    store = RoomStore()
    _churn(store, 20)
    store.submit(Command(ADD, "x", "x1", "tx"))
    store.submit(Command(ADD, "y", "y1", "ty"))
    store.submit(Command(MOVE, "m", "y1", index=0))
    assert store.queue == replay(store.events) == [("y1", "ty"), ("x1", "tx")]
    store.queue.append(("junk", "j"))  # a returned list is a copy, never the cache
    assert store.queue == replay(store.events)
    store.events = store.events[:-1]   # shortened/replaced history is rebuilt from scratch
    assert store.queue == replay(store.events) == [("x1", "tx"), ("y1", "ty")]
    store.events = store.events + [store.events[-1].__class__(len(store.events) + 1, CLEAR)]
    assert store.queue == []


class _Counted(str):
    """An item id that counts how often it is compared against another id (#6029)."""
    compares = 0

    def __eq__(self, other):
        type(self).compares += 1
        return str.__eq__(self, other)

    __hash__ = str.__hash__


def test_queue_commands_do_not_rescan_the_whole_queue_for_membership():
    _Counted.compares = 0
    s = RoomStore()
    for n in range(400):
        assert add(s, f"k{n}", _Counted(f"/m/{n}.mp3")).ok
    assert not add(s, "dup", _Counted("/m/7.mp3")).ok
    assert not s.submit(Command(REMOVE, "gone", _Counted("/m/none.mp3"))).ok
    assert s.submit(Command(MOVE, "mv", _Counted("/m/399.mp3"), index=0)).ok
    assert s.submit(Command(REMOVE, "rm", _Counted("/m/5.mp3"))).ok
    # A linear scan per command costs ~N*N/2 = 80000 comparisons here.
    assert _Counted.compares < 400 * 20
    assert [i for i, _ in s.queue][:2] == ["/m/399.mp3", "/m/0.mp3"]
    assert len(s.queue) == 399


def test_incremental_membership_survives_clear_remove_readd_and_replica_ingest():
    s = RoomStore()
    for n in range(5):
        assert add(s, f"a{n}", f"i{n}").ok
    assert s.submit(Command(REMOVE, "r", "i2")).ok
    assert not s.submit(Command(REMOVE, "r2", "i2")).ok
    assert add(s, "re", "i2").ok
    assert not add(s, "d", "i2").ok
    assert s.submit(Command(CLEAR, "c")).ok
    assert s.queue == []
    assert add(s, "again", "i0").ok
    replica = Replica()
    assert replica.ingest(s.events_since(0))
    assert replica.queue == s.queue == [("i0", "I0")]
