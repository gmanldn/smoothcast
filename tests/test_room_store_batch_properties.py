"""Exhaustive, independent model of bulk queue semantics (#5002)."""
from itertools import combinations

import pytest

from room_store import ADD, Command, Replica, RoomStore, replay


def _store(size):
    store = RoomStore()
    items = [f"item-{i}" for i in range(size)]
    for item in items:
        assert store.submit(Command(ADD, f"add-{item}", item, item.upper())).ok
    return store, items


def _model(items, selected, kind, direction):
    """Place selected items by absolute index, then fill the remaining slots.

    This intentionally does not use the implementation's adjacent-swap/event
    algorithm. A selected run at a boundary is stationary; all other selected
    items cross exactly one unselected item in the requested direction.
    """
    selected = set(selected)
    if kind == "remove_many":
        return [item for item in items if item not in selected]
    positions = [i for i, item in enumerate(items) if item in selected]
    result = [None] * len(items)
    for ordinal, index in enumerate(positions):
        if direction == "earlier":
            target = index if index == ordinal else index - 1
        else:
            distance_from_end = len(positions) - ordinal
            target = index if index == len(items) - distance_from_end else index + 1
        assert result[target] is None
        result[target] = items[index]
    unselected = iter(item for item in items if item not in selected)
    return [next(unselected) if item is None else item for item in result]


@pytest.mark.parametrize("size", range(1, 8))
@pytest.mark.parametrize("kind,direction", [
    ("move_many", "earlier"), ("move_many", "later"), ("remove_many", ""),
])
def test_every_selection_matches_independent_model(size, kind, direction):
    for count in range(1, size + 1):
        for indices in combinations(range(size), count):
            store, items = _store(size)
            selected = [items[i] for i in reversed(indices)]  # request order is not queue order
            expected = _model(items, selected, kind, direction)
            before = store.snapshot()
            prefix = tuple(store.events)
            replica = Replica()
            assert replica.ingest(list(prefix))
            assert store.submit_batch("stale", kind, selected, direction,
                                      expected_revision=before.revision - 1) == ()
            assert store.snapshot() == before
            events = store.submit_batch("batch", kind, selected, direction,
                                        expected_revision=before.revision)
            assert bool(events) == (expected != items), (size, indices, kind, direction)
            assert store.revision == before.revision + len(events)
            assert tuple(store.events[:before.revision]) == prefix
            assert [e.seq for e in events] == list(range(before.revision + 1, store.revision + 1))
            assert before.items == tuple((item, item.upper()) for item in items)
            assert store.queue == [(item, item.upper()) for item in expected]
            assert replay(store.events) == store.queue
            assert replica.ingest(list(reversed(events)))
            assert replica.ingest(store.events)
            assert replica.queue == store.queue and replica.revision == store.revision
            fresh = Replica()
            assert fresh.ingest(store.events)
            assert fresh.queue == store.queue
            if events:
                after = store.snapshot()
                assert store.submit_batch("batch", kind, selected, direction,
                                          expected_revision=store.revision) == ()
                assert store.snapshot() == after


@pytest.mark.parametrize("kind,paths,direction", [
    ("unknown", ["item-0"], ""),
    ("remove_many", [], ""),
    ("remove_many", ["item-0", "item-0"], ""),
    ("remove_many", [""], ""),
    ("remove_many", [None], ""),
    ("remove_many", "item-0", ""),
    ("move_many", ["item-0"], "sideways"),
    ("remove_many", [f"x{i}" for i in range(1001)], ""),
])
def test_malformed_batch_is_atomic(kind, paths, direction):
    store, _ = _store(3)
    before = store.snapshot()
    with pytest.raises(ValueError, match="invalid queue batch"):
        store.submit_batch("invalid", kind, paths, direction, expected_revision=before.revision)
    assert store.snapshot() == before
    assert len(store.events) == before.revision


def test_missing_target_or_unavailable_atomic_journal_cannot_partially_commit():
    store, _ = _store(3)
    before = store.snapshot()
    assert store.submit_batch("missing", "remove_many", ["item-0", "missing"],
                              expected_revision=before.revision) == ()
    assert store.snapshot() == before

    class RefuseIndividualWrites:
        def append(self, *args):
            pytest.fail("batch must not attempt an individual journal write")

    store.journal = RefuseIndividualWrites()
    with pytest.raises(RuntimeError, match="Atomic journal batch"):
        store.submit_batch("journal", "remove_many", ["item-0", "item-2"],
                           expected_revision=before.revision)
    assert store.snapshot() == before
    assert len(store.events) == before.revision
