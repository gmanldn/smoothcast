"""The room store remembers command keys for a bounded retry horizon (#6043)."""
import room_store
from room_store import ADD, CLEAR, Command, RoomStore


def test_command_memory_is_bounded_for_distinct_rejected_keys(monkeypatch):
    monkeypatch.setattr(room_store, "MAX_SEEN_KEYS", 50, raising=False)
    store = RoomStore()
    for n in range(500):
        store.submit(Command(CLEAR, f"k{n}", base_revision=-1))   # always rejected
    assert len(store._seen) <= 50


def test_command_memory_is_bounded_for_accepted_keys_and_events_are_kept(monkeypatch):
    monkeypatch.setattr(room_store, "MAX_SEEN_KEYS", 50, raising=False)
    store = RoomStore()
    for n in range(200):
        assert store.submit(Command(ADD, f"k{n}", f"item{n}")).ok
    assert len(store._seen) <= 50
    assert len(store.events) == 200 and store.revision == 200


def test_retry_inside_the_horizon_is_still_ignored(monkeypatch):
    monkeypatch.setattr(room_store, "MAX_SEEN_KEYS", 50, raising=False)
    store = RoomStore()
    store.submit(Command(ADD, "a", "x"))
    store.submit(Command(CLEAR, "c"))
    for n in range(40):
        store.submit(Command(ADD, f"k{n}", f"item{n}"))
    again = store.submit(Command(CLEAR, "c"))
    assert again.duplicate and store.revision == 42 and len(store.queue) == 40


def test_restore_keys_keeps_the_newest_keys_and_leaves_events_alone(monkeypatch):
    monkeypatch.setattr(room_store, "MAX_SEEN_KEYS", 10, raising=False)
    events = [room_store.Event(n, ADD, f"i{n}", f"I{n}") for n in range(1, 31)]
    store = RoomStore(events=list(events))
    store.restore_keys([(e, f"k{e.seq}") for e in events])
    assert list(store._seen) == [f"k{n}" for n in range(21, 31)]
    assert store.revision == 30 and len(store.queue) == 30
    assert store.submit(Command(ADD, "k30", "i30")).duplicate


def test_batch_commits_also_stay_inside_the_command_memory_bound(monkeypatch):
    """submit_batch records its key too, so it must trim like every other writer (#6043)."""
    monkeypatch.setattr(room_store, "MAX_SEEN_KEYS", 20, raising=False)
    store = RoomStore()
    for n in range(5):
        assert store.submit(Command(ADD, f"a{n}", f"item{n}")).ok
    for n in range(100):
        direction = "earlier" if n % 2 == 0 else "later"
        assert store.submit_batch(f"b{n}", "move_many", ["item2"], direction)
    assert len(store._seen) <= 20
    assert "b99" in store._seen and "b0" not in store._seen
