import random

import pytest

from room_events import QueueStore, replay


def test_replay_reproduces_state():
    store = QueueStore()
    store.submit("1", "add", ["a", "b", "c"])
    store.submit("2", "move", 0, 2)
    store.submit("3", "remove", 1)
    rebuilt = replay(store.log)
    assert rebuilt.items == store.state.items == ["b", "a"]
    assert rebuilt.revision == store.state.revision == 3


def test_command_id_is_idempotent():
    store = QueueStore()
    first = store.submit("x", "add", ["a"])
    again = store.submit("x", "add", ["a", "b"])
    assert first == again and store.state.items == ["a"] and store.state.revision == 1


def test_revision_fence_rejects_stale_edit_and_allows_retry():
    store = QueueStore()
    store.submit("1", "add", ["a"])
    assert store.submit("2", "add", ["b"], expected_revision=0) == ()
    assert store.state.items == ["a"]
    assert store.submit("2", "add", ["b"], expected_revision=1)
    assert store.state.items == ["a", "b"]


def test_noops_emit_no_events():
    store = QueueStore()
    assert store.submit("1", "remove", 0) == ()
    assert store.submit("2", "clear") == ()
    store.submit("3", "add", ["a", "a"])
    assert store.submit("4", "add", ["a"]) == ()
    assert store.state.revision == 1 and store.state.items == ["a"]


def test_remove_many_commits_one_replayable_event_and_deduplicates_paths():
    store = QueueStore()
    store.submit("add", "add", ["a", "b", "c", "d"])
    events = store.submit("remove", "remove_many", ["a", "c", "a"])
    assert len(events) == 1
    assert events[0].data == (2, 0)
    assert store.state.items == ["b", "d"]
    assert store.state.revision == 2
    assert replay(store.log).items == ["b", "d"]
    assert store.submit("remove", "remove_many", ["a", "c"]) == events
    assert store.state.revision == 2


def test_remove_many_keeps_large_queue_replayable_in_one_revision():
    items = [f"track-{index}" for index in range(5000)]
    expected = items[1::2]
    store = QueueStore(items)
    store.submit("bulk", "remove_many", items[::2])
    assert store.state.revision == 2
    assert store.state.items == expected
    assert replay(store.log).items == expected


def test_replace_is_one_replayable_event_and_preserves_the_live_list():
    live = ["old"]
    store = QueueStore(live)
    events = store.submit("restore", "replace", ["b", "b", "a"])

    assert len(events) == 1 and events[0].kind == "replaced"
    assert live is store.state.items and live == ["b", "a"]
    assert store.revision == 2
    assert replay(store.log).items == live
    assert store.submit("restore", "replace", ["ignored"]) == events
    assert live == ["b", "a"]


def test_replace_noop_and_invalid_payload():
    store = QueueStore(["a", "b"])
    assert store.submit("same", "replace", ["a", "b"]) == ()
    assert store.revision == 1
    with pytest.raises(ValueError, match="non-empty paths"):
        store.submit("bad", "replace", ["", "b"])


def test_unknown_command_raises():
    with pytest.raises(ValueError):
        QueueStore().submit("1", "explode")


@pytest.mark.parametrize("seed", range(25))
def test_random_commands_with_retries_replay_to_same_state_without_duplicates(seed):
    rng = random.Random(seed)
    store = QueueStore()
    issued = []
    for n in range(80):
        if issued and rng.random() < 0.3:  # retry / duplicate delivery
            cid, kind, args = rng.choice(issued)
        else:
            cid, kind = f"c{n}", rng.choice(["add", "add", "remove", "move", "clear"])
            args = {"add": ([f"p{rng.randrange(12)}" for _ in range(3)],),
                    "remove": (rng.randrange(-1, 8),),
                    "move": (rng.randrange(8), rng.randrange(8)),
                    "clear": ()}[kind]
            issued.append((cid, kind, args))
        store.submit(cid, kind, *args)
    assert [e.seq for e in store.log] == list(range(1, len(store.log) + 1))
    assert len(set(store.state.items)) == len(store.state.items)
    rebuilt = replay(store.log)
    assert rebuilt.items == store.state.items and rebuilt.revision == store.state.revision


def test_store_adopts_a_live_list_in_place():
    live = ["a", "b", "c"]
    store = QueueStore(live)
    store.submit("m", "move", 0, 2)
    assert live == ["b", "c", "a"] and store.state.items is live


def test_outside_edits_and_rebinds_are_logged_so_replay_matches_live_queue():
    class Window:
        queue = ["a", "b"]

    window = Window()
    from room_events import store_for
    store = store_for(window)
    window.queue.append("c")            # direct in-place edit
    store.submit("m", "move", 0, 2)
    window.queue = ["z", "y"]           # list rebound (shuffle / checkpoint restore)
    store = store_for(window)
    store.submit("r", "remove", 0)
    assert replay(store.log).items == window.queue == ["y"]
    assert replay(store.log).revision == store.state.revision



def test_queue_snapshot_keeps_items_and_revision_together():
    live = ["first"]
    store = QueueStore(live)
    before = store.snapshot()

    live.append("second")
    after = store.snapshot()
    assert before.items == ("first",)
    assert after.items == ("first", "second")
    assert after.revision == before.revision + 1

    store.submit("clear-1", "clear", expected_revision=after.revision)
    assert after.items == ("first", "second")
    assert store.snapshot().items == ()
    assert store.revision == after.revision + 1


@pytest.mark.parametrize(("direction", "expected"), [
    ("earlier", ["b", "c", "a", "e", "d", "f"]),
    ("later", ["a", "d", "b", "c", "f", "e"]),
])
def test_move_many_keeps_selected_order_and_commits_one_revision(direction, expected):
    live = ["a", "b", "c", "d", "e", "f"]
    store = QueueStore(live)
    revision = store.revision
    assert not store.submit("stale", "move_many", ["b", "c", "e"], direction,
                            expected_revision=revision - 1)
    assert live == ["a", "b", "c", "d", "e", "f"]
    events = store.submit("move", "move_many", ["e", "b", "c"], direction,
                          expected_revision=revision)
    assert len(events) == 1
    assert live == expected
    assert store.revision == revision + 1
    assert replay(store.log).items == expected
    assert store.submit("move", "move_many", ["e", "b", "c"], direction) == events
    assert store.revision == revision + 1


def test_move_many_rejects_unknown_path_without_partial_change():
    store = QueueStore(["a", "b", "c"])
    revision = store.revision
    assert not store.submit("missing", "move_many", ["b", "gone"], "earlier")
    assert store.snapshot().items == ("a", "b", "c")
    assert store.revision == revision


def test_add_rejects_bare_string_and_skips_non_path_entries():
    store = QueueStore(["a"])
    with pytest.raises(ValueError):
        store.submit("bare", "add", "xy")
    assert store.snapshot().items == ("a",)
    events = store.submit("mixed", "add", ["", None, 7, "b", "b"])
    assert [e.data for e in events] == [("b",)]
    assert store.snapshot().items == ("a", "b")
    assert replay(store.log).items == ["a", "b"]
    assert not store.submit("junk", "add", ["", None])


def test_index_commands_ignore_bool_and_non_int_indices():
    store = QueueStore(["a", "b", "c"])
    assert not store.submit("t", "remove", True)
    assert not store.submit("s", "remove", "0")
    assert not store.submit("f", "move", 0.0, 1)
    assert not store.submit("b", "move", False, 2)
    assert store.snapshot().items == ("a", "b", "c")


def test_remove_many_and_move_many_reject_bare_string_and_ignore_non_paths():
    store = QueueStore(["a", "b", "c"])
    with pytest.raises(ValueError):
        store.submit("rm", "remove_many", "abc")
    with pytest.raises(ValueError):
        store.submit("mv", "move_many", "abc", "earlier")
    assert not store.submit("rm2", "remove_many", [None, 3, "zz"])
    assert store.snapshot().items == ("a", "b", "c")
    assert store.submit("rm3", "remove_many", [None, "b"])
    assert store.snapshot().items == ("a", "c")


def _state(*items):
    from room_events import QueueState
    return QueueState(list(items), 0)


@pytest.mark.parametrize("kind,data", [
    ("removed", (-1,)), ("removed", (9,)), ("removed", (0, 9)), ("removed", (0, 0)),
    ("removed", ()), ("removed", (True,)), ("moved", (0, 9)), ("moved", (0, -1)),
    ("moved", (-1, 0)), ("moved", (0,)), ("added", "xy"), ("added", ("",)),
    ("added", ()), ("replaced", "xy"), ("replaced", (1, 2)), ("cleared", (1,)),
    ("bogus", ()),
])
def test_replay_rejects_malformed_journal_events_atomically(kind, data):
    from room_events import Event, apply
    state = _state("a", "b", "c")
    with pytest.raises(ValueError):
        apply(state, Event(1, kind, data))
    assert state.items == ["a", "b", "c"] and state.revision == 0


def test_replay_rejects_gap_duplicate_and_restart_sequence_numbers():
    from room_events import Event
    for events in ([Event(2, "cleared", ())],
                   [Event(1, "added", ("a",)), Event(1, "added", ("b",))],
                   [Event(1, "added", ("a",)), Event(3, "cleared", ())]):
        with pytest.raises(ValueError):
            replay(events)


def test_restore_from_corrupt_journal_raises_instead_of_building_a_bad_store():
    from room_events import Event
    with pytest.raises(ValueError):
        QueueStore.restore([Event(1, "added", ("a",)), Event(2, "removed", (5,))])


@pytest.mark.parametrize("args", [(), (1,)])
def test_missing_command_arguments_are_value_errors_and_not_remembered(args):
    store = QueueStore(["a", "b"])
    with pytest.raises(ValueError):
        store.submit("c", "move_many" if args else "remove")
    assert not store.has_command("c") and store.state.items == ["a", "b"]
    assert store.state.revision == 1

def test_add_at_inserts_durably_and_replays():
    store = QueueStore(["a", "c"])
    events = store.submit("1", "add_at", ["b"], 1)
    assert len(events) == 1 and events[0].kind == "replaced"
    assert store.state.items == ["a", "b", "c"]
    assert store.state.revision == 2
    assert replay(store.log).items == ["a", "b", "c"]


def test_add_at_clamps_position_and_deduplicates_like_append():
    store = QueueStore(["a"])
    store.submit("1", "add_at", ["a", "b"], 5)      # duplicate dropped, end clamped
    assert store.state.items == ["a", "b"]
    assert store.submit("2", "add_at", ["b"], 0) == ()   # nothing new -> no event
    assert store.state.items == ["a", "b"] and store.state.revision == 2


def test_add_at_front_and_batch_stay_contiguous():
    store = QueueStore(["a", "d"])
    store.submit("1", "add_at", ["b", "c"], 1)
    assert store.state.items == ["a", "b", "c", "d"]
    store.submit("2", "add_at", ["z"], 0)
    assert store.state.items == ["z", "a", "b", "c", "d"]
    assert replay(store.log).items == store.state.items


def test_add_at_is_idempotent_and_revision_fenced():
    store = QueueStore(["a"])
    first = store.submit("k", "add_at", ["b"], 0)
    assert first and store.state.items == ["b", "a"]
    assert store.submit("k", "add_at", ["z"], 0) == first    # same id, no second effect
    assert store.state.items == ["b", "a"]
    assert store.submit("other", "add_at", ["c"], 1, expected_revision=0) == ()
    assert store.state.items == ["b", "a"]


def test_add_at_rejects_a_non_integer_or_missing_position():
    store = QueueStore(["a"])
    with pytest.raises(ValueError):
        store.submit("1", "add_at", ["b"], "next")
    with pytest.raises(ValueError):
        store.submit("2", "add_at", ["b"])
    assert store.state.items == ["a"] and store.state.revision == 1

