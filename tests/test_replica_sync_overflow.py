"""A peer page with an out-of-range integer must not stop the other peers syncing (#5760)."""
import replica_manager
import replica_store

ENTRY = {"content_key": "kkkkkk", "kind": "music", "title": "T", "sort_title": "t"}


CHANGES = {"epoch": "e", "to": 1, "more": False, "changes": []}


def _snapshot(entry=None, at_seq=1):
    return {"epoch": "e", "at_seq": at_seq, "next": None, "entries": [{**ENTRY, **(entry or {})}]}


def _manager(tmp_path, bodies):
    store = replica_store.ReplicaStore(tmp_path / "r.sqlite3")
    for origin in bodies:
        store.touch_origin(origin, origin, 1.0)
    return store, replica_manager.ReplicaManager(
        store, lambda origin, path, params: (200, bodies[origin] if path.endswith("snapshot") else CHANGES),
        clock=lambda: 2.0)


def test_out_of_range_entry_integer_is_a_failed_sync_not_an_exception(tmp_path):
    for bad in (_snapshot({"year": 2 ** 70}), _snapshot({"size": 2 ** 70}), _snapshot(at_seq=2 ** 70)):
        _store, manager = _manager(tmp_path, {"bad": bad})
        assert manager.sync("bad") is False


def test_tick_still_syncs_later_peers_after_an_overflowing_one(tmp_path):
    store, manager = _manager(tmp_path, {
        "a-bad": _snapshot({"year": 2 ** 70}), "z-good": _snapshot()})
    synced = manager.tick()
    assert synced == ["z-good"]
    assert store.origin("z-good")["state"] == "fresh" or store.origin("z-good")["fail_count"] == 0
