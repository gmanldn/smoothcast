"""GTK-free publication and copy isolation for LAN status snapshots."""
from __future__ import annotations

import portal_status


def test_published_status_is_versioned_aged_and_isolated_from_mutation():
    now = [10.0]
    snapshot = portal_status.PublishedStatus(clock=lambda: now[0])
    assert snapshot.read() is None
    source = {"queue": [{"title": "Film"}]}
    assert snapshot.publish(source) == 1
    source["queue"][0]["title"] = "Changed after publish"
    first = snapshot.read()
    assert first is not None
    assert first["queue"][0]["title"] == "Film"
    assert first["snapshot_version"] == 1 and first["snapshot_age_ms"] == 0
    first["queue"][0]["title"] = "Changed by HTTP enrichment"
    now[0] = 10.025
    second = snapshot.read()
    assert second is not None
    assert second["queue"][0]["title"] == "Film"
    assert second["snapshot_version"] == 1 and second["snapshot_age_ms"] == 25
    assert snapshot.publish({"queue": []}) == 2

def test_readers_complete_while_replacement_is_prepared(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor, wait
    from threading import Event

    snapshot = portal_status.PublishedStatus()
    old = {"queue": [{"title": "Old"}], "target": "A"}
    new = {"queue": [{"title": "New"}], "target": "B"}
    assert snapshot.publish(old) == 1
    preparing, release = Event(), Event()
    real_copy = portal_status.deepcopy

    def blocked_copy(value):
        if value is new:
            preparing.set()
            assert release.wait(10), "test did not release publisher"
        return real_copy(value)

    monkeypatch.setattr(portal_status, "deepcopy", blocked_copy)
    with ThreadPoolExecutor(max_workers=11) as pool:
        publisher = pool.submit(snapshot.publish, new)
        try:
            assert preparing.wait(5)
            reads = [pool.submit(snapshot.read) for _ in range(10)]
            done, pending = wait(reads, timeout=5)
            assert len(done) == 10 and not pending
            for result in reads:
                value = result.result()
                assert value["snapshot_version"] == 1
                assert value["queue"] == old["queue"] and value["target"] == "A"
        finally:
            release.set()
        assert publisher.result(timeout=5) == 2
    new["queue"][0]["title"] = "Mutated"
    value = snapshot.read()
    assert value["snapshot_version"] == 2
    assert value["queue"] == [{"title": "New"}] and value["target"] == "B"
