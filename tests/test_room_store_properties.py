"""SCR-Q3 (#9373): the invariants in the ``room_store`` docstring, under any interleaving.

``SMOOTHCAST_PROPERTY_SCALE=20`` multiplies the example counts for a deeper run
(``room-model-nightly.yml``).
"""
import dataclasses
import os
import random
import time

import pytest

import room_events
import room_service
import room_store as rs

SCALE = max(1, int(os.environ.get("SMOOTHCAST_PROPERTY_SCALE", "1")))
ITEMS = "abcdef"
ACTORS = 5
KINDS = (rs.ADD,) * 5 + (rs.REMOVE,) * 3 + (rs.MOVE,) * 3 + (rs.CLEAR,)
_spent: dict[str, float] = {}


@pytest.fixture(autouse=True)
def _processor_time(request):
    began = time.process_time()
    yield
    _spent[request.node.name] = time.process_time() - began


def commands(rng, length):
    """Interleaved commands from five actors; some are duplicate deliveries of earlier ones."""
    sent: list[rs.Command] = []
    chance = rng.random  # much faster than randrange and choice, which took a third of the run
    for n in range(length):
        if sent and chance() < 0.15:
            yield sent[int(chance() * len(sent))]
            continue
        kind = KINDS[int(chance() * len(KINDS))]
        command = rs.Command(kind, f"actor{int(chance() * ACTORS)}-{n}", ITEMS[int(chance() * len(ITEMS))],
                             index=int(chance() * 9) - 1)
        if kind == rs.MOVE and chance() < 0.5:  # beside a neighbour, which may be gone (#9371)
            command = dataclasses.replace(command, beside=tuple(
                (rng.choice(("before", "after")), other)
                for other in rng.sample([i for i in ITEMS if i != command.item], rng.randint(1, 3))))
        sent.append(command)
        yield command


def model(queue, command):
    """The whole queue, as a plain list of ids."""
    item, index = command.item, command.index
    if command.kind == rs.ADD and item not in queue:
        queue.insert(len(queue) if index < 0 else index, item)
    elif command.kind == rs.REMOVE and item in queue:
        queue.remove(item)
    elif command.kind == rs.MOVE and item in queue:
        choice = next((c for c in command.beside if c[1] in queue), None)
        if command.beside and choice is None:
            return
        queue.remove(item)
        if choice is not None:
            index = queue.index(choice[1]) + (choice[0] == "after")
        queue.insert(max(0, index), item)
    elif command.kind == rs.CLEAR:
        queue.clear()


def ids(store):
    return [item for item, _title in store.queue]


def test_store_matches_a_list_model_for_ten_thousand_sequences():
    """STABLE-ID, UNIQUE, NO-RESURRECTION: any divergence from the list breaks one of them."""
    for seed in range(10_000 * SCALE):
        store, queue, seen = rs.RoomStore(), [], set()
        for command in commands(random.Random(seed), 12):
            if command.key not in seen:
                seen.add(command.key)
                model(queue, command)
            store.submit(command)
            assert ids(store) == queue, f"seed {seed}: {command}"


def test_every_step_keeps_the_invariants():
    """STABLE-ID, UNIQUE, NO-RESURRECTION, GAPLESS, checked after each command."""
    for seed in range(200 * SCALE):
        store, gone = rs.RoomStore(), set()
        for command in commands(random.Random(seed), 40):
            before, revision = ids(store), store.revision
            result = store.submit(command)
            after = ids(store)
            assert len(after) == len(set(after))
            assert [e.seq for e in store.events] == list(range(1, store.revision + 1))
            back = gone.intersection(after)
            if back:
                assert back == {command.item} and command.kind == rs.ADD and not result.duplicate
            if result.duplicate or not result.ok:
                assert (after, store.revision) == (before, revision)
            gone = (gone | set(before)) - set(after)


def test_batch_moves_and_removes_keep_stable_ids_and_gapless_sequence():
    """STABLE-ID, UNIQUE, GAPLESS for move-by-neighbour and bulk remove."""
    for seed in range(300 * SCALE):
        rng = random.Random(seed)
        store = rs.RoomStore()
        for item in ITEMS:
            store.submit(rs.Command(rs.ADD, "add-" + item, item))
        for n in range(12):
            before = ids(store)
            if not before:
                break
            chosen = rng.sample(before, rng.randint(1, len(before)))
            kind = rng.choice(("move_many", "move_many", "remove_many"))
            store.submit_batch(f"batch-{n}", kind, chosen, rng.choice(("earlier", "later")))
            after = ids(store)
            assert len(after) == len(set(after))
            assert set(after) == set(before) - (set(chosen) if kind == "remove_many" else set())
            assert store.submit_batch(f"batch-{n}", "remove_many", list(ITEMS)) == () and ids(store) == after
        assert [e.seq for e in store.events] == list(range(1, store.revision + 1))


def test_replaying_events_and_prefixes_twice_changes_nothing():
    """NO-RESURRECTION: a replica ignores events it has already applied."""
    for seed in range(100 * SCALE):
        store = rs.RoomStore()
        for command in commands(random.Random(seed), 30):
            store.submit(command)
        assert rs.replay(store.events) == rs.replay(store.events) == store.queue
        replica = rs.Replica()
        assert replica.ingest(store.events)
        state = (list(replica.queue), replica.revision)
        for cut in range(len(store.events) + 1):
            assert replica.ingest(store.events[:cut])
            assert (replica.queue, replica.revision) == state


@pytest.mark.parametrize("first", [["a"], ["gone"]])
def test_a_batch_that_did_nothing_does_nothing_when_redelivered_later(first):
    """NO-RESURRECTION: a no-op move of the head, or a remove of a missing item, spends its key."""
    store = rs.RoomStore()
    for item in "ab":
        store.submit(rs.Command(rs.ADD, "add-" + item, item))
    kind = "move_many" if first == ["a"] else "remove_many"
    assert store.submit_batch("once", kind, first, "earlier") == ()
    store.submit(rs.Command(rs.MOVE, "move", "b", index=0))
    store.submit(rs.Command(rs.ADD, "late", "gone"))
    assert store.submit_batch("once", kind, first, "earlier") == ()
    assert ids(store) == ["b", "a", "gone"]


@pytest.mark.parametrize("bad", [
    {"item": "b", "title": 5}, {"item": "b", "index": "1"}, {"item": "b", "index": True},
    {"item": 7}, {"item": ["b"]},
])
def test_a_malformed_command_is_rejected_and_never_poisons_the_log(bad):
    """VALID-LOG: before #9373 these were recorded, and every later read of the queue raised."""
    store = rs.RoomStore()
    assert store.submit(rs.Command(rs.ADD, "k1", "a")).ok
    result = store.submit(rs.Command(rs.ADD, "k2", **bad))
    assert (result.ok, result.reason) == (False, "bad_command")
    assert ids(store) == ["a"] and store.revision == 1


def test_service_retries_from_five_actors_apply_once():
    """NO-RESURRECTION through the facade the adapters use."""
    room = room_service.RoomService()
    adds = [{"kind": "add", "key": f"actor{n}", "item": f"item{n}"} for n in range(ACTORS)]
    for payload in adds:
        assert room.command(payload)["ok"]
    assert room.command({"kind": "remove", "key": "remove", "item": "item0"})["ok"]
    for payload in adds:
        assert room.command(payload)["duplicate"]
    assert [row["item"] for row in room.snapshot()["queue"]["items"]] == ["item1", "item2", "item3", "item4"]


@pytest.fixture(params=["daemon", "desktop"])
def room(request):
    """The facade over each queue store, holding a to f in order."""
    if request.param == "desktop":
        return room_service.RoomService(queue_store=room_events.QueueStore(list(ITEMS)))
    service = room_service.RoomService()
    for item in ITEMS:
        assert service.command({"kind": "add", "key": "add-" + item, "item": item})["ok"]
    return service


def move_beside(room, *beside, key="drop", item="e"):
    return room.command({"kind": "move", "key": key, "item": item, "beside": list(beside)})


@pytest.mark.parametrize("beside, order", [
    (("before", "b"), "aebcdf"), (("after", "b"), "abecdf"),
    (("before", "a"), "eabcdf"), (("after", "f"), "abcdfe"), (("before", "f"), "abcdef"),
])
def test_a_neighbour_move_lands_beside_the_neighbour(room, beside, order):
    assert move_beside(room, beside)["ok"]
    assert "".join(room._queue_paths()) == order


def test_a_neighbour_move_follows_the_neighbour_through_concurrent_edits(room):
    """The queue moved on after the drag began; no revision is needed and the place is still right."""
    for payload in ({"kind": "remove", "item": "a"}, {"kind": "add", "item": "new"},
                    {"kind": "move", "item": "b", "index": 3}):
        assert room.command({**payload, "key": "other-" + payload["kind"]})["ok"]
    assert room._queue_paths() == ["c", "d", "e", "b", "f", "new"]
    assert move_beside(room, ("before", "b"), item="f")["ok"]
    assert room._queue_paths() == ["c", "d", "e", "f", "b", "new"]


def test_a_removed_neighbour_falls_back_to_the_next_choice(room):
    assert room.command({"kind": "remove", "key": "gone", "item": "b"})["ok"]
    assert move_beside(room, ("before", "b"), ("after", "a"), ("before", "f"))["ok"]
    assert "".join(room._queue_paths()) == "aecdf"


def test_with_every_neighbour_removed_the_item_keeps_its_place(room):
    for item in "ab":
        assert room.command({"kind": "remove", "key": "gone-" + item, "item": item})["ok"]
    revision = room.queue_revision()
    reply = move_beside(room, ("before", "b"), ("after", "a"))
    assert (reply["ok"], reply["reason"]) == (False, "neighbour_gone")
    assert "".join(room._queue_paths()) == "cdef" and room.queue_revision() == revision
    # NO-RESURRECTION: a late retry does not act once the neighbour is back.
    assert room.command({"kind": "add", "key": "back", "item": "b"})["ok"]
    move_beside(room, ("before", "b"), ("after", "a"))
    assert "".join(room._queue_paths()) == "cdefb"


def test_a_repeated_neighbour_move_applies_once(room):
    assert move_beside(room, ("before", "b"))["ok"]
    assert room.command({"kind": "move", "key": "other", "item": "e", "index": 5})["ok"]
    assert move_beside(room, ("before", "b"))["duplicate"]
    assert "".join(room._queue_paths()) == "abcdfe"


@pytest.mark.parametrize("beside", [
    "b", [["above", "b"]], [["before"]], [["before", 7]], [["before", ""]], [["before", "b"]] * 4, None,
    [[["before"], "b"]],
])
def test_a_malformed_neighbour_is_refused(room, beside):
    reply = room.command({"kind": "move", "key": "bad", "item": "e", "beside": beside})
    assert (reply["ok"], reply["reason"]) == (False, "bad_payload")
    assert "".join(room._queue_paths()) == ITEMS


@pytest.mark.skipif(SCALE > 1, reason="opt-in scale: set SMOOTHCAST_PROPERTY_SCALE=20 for deeper cases")
def test_the_normal_run_takes_under_five_seconds_of_processor_time():
    """Processor time, not the clock: a busy machine must not fail this. Runs last in the file."""
    assert sum(_spent.values()) < 5, _spent
