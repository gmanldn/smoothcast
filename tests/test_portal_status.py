"""GTK-free publication and copy isolation for LAN status snapshots."""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import portal_status


def _desktop_status_publisher():
    source_path = Path(__file__).resolve().parents[1] / "src" / "cast_ui_timers.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    controller = next(node for node in tree.body
                      if isinstance(node, ast.ClassDef) and node.name == "UiTimerController")
    method = next(node for node in controller.body
                  if isinstance(node, ast.FunctionDef) and node.name == "_publish_core_status")
    namespace = {}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(source_path), "exec"), namespace)
    return namespace["_publish_core_status"]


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


def test_desktop_paused_heartbeats_reuse_identical_snapshot_until_target_changes(monkeypatch):
    now = [0.0]
    snapshot = portal_status.PublishedStatus(clock=lambda: now[0])
    window = SimpleNamespace(
        _closing=False,
        _core_status=snapshot,
        session=None,
        external=False,
        _url_cast_url=None,
        device_state="PAUSED",
        target="Receiver A",
        _device=lambda: window.target,
    )
    publish = _desktop_status_publisher()
    timer = SimpleNamespace(w=window)

    copy_calls = []
    real_deepcopy = portal_status._detach

    def count_copy(value):
        copy_calls.append(value)
        return real_deepcopy(value)

    monkeypatch.setattr(portal_status, "_detach", count_copy)
    assert publish(timer) is True
    assert snapshot.peek() == (1, {
        "active": False, "state": "PAUSED", "mode": "", "target": "Receiver A",
    })
    assert len(copy_calls) == 1

    for tick in range(1, 30):
        now[0] = tick * 2.0
        assert publish(timer) is True
        assert snapshot.peek()[0] == 1
        assert len(copy_calls) == 1

    now[0] += 1.0
    assert snapshot.read()["snapshot_age_ms"] == 1000
    now[0] += 1.0
    assert publish(timer) is True
    refreshed = snapshot.read()
    assert refreshed["snapshot_version"] == 1
    assert refreshed["snapshot_age_ms"] == 0
    assert len(copy_calls) == 3  # the two reads copy; the heartbeat publish does not

    window.target = "Receiver B"
    now[0] += 2.0
    assert publish(timer) is True
    changed = snapshot.read()
    assert changed["snapshot_version"] == 2
    assert changed["target"] == "Receiver B"
    assert changed["snapshot_age_ms"] == 0
    assert len(copy_calls) == 5  # changed publication plus the final read

def test_readers_complete_while_replacement_is_prepared(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor, wait
    from threading import Event

    snapshot = portal_status.PublishedStatus()
    old = {"queue": [{"title": "Old"}], "target": "A"}
    new = {"queue": [{"title": "New"}], "target": "B"}
    assert snapshot.publish(old) == 1
    preparing, release = Event(), Event()
    real_copy = portal_status._detach

    def blocked_copy(value):
        if value is new:
            preparing.set()
            assert release.wait(10), "test did not release publisher"
        return real_copy(value)

    monkeypatch.setattr(portal_status, "_detach", blocked_copy)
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


def test_event_key_reports_action_and_queue_feedback_without_playhead_churn():
    from portal import _Handler

    snapshot = portal_status.PublishedStatus()
    room = SimpleNamespace(seq=1)
    handler = SimpleNamespace(server=SimpleNamespace(
        status_peek=snapshot.peek, uploads=None, room=room, link_jobs=None))
    def key():
        return _Handler._event_key(handler)
    before = key()
    room.seq += 1
    assert key() != before  # presence even before desktop status is available

    state = {"queue": [{"id": "a", "title": "Film", "contributor": "Ann"}],
             "position": 1, "preparing": False, "cast_feedback": None}
    snapshot.publish(state)
    before = key()
    state["position"] = 2
    snapshot.publish(state)
    assert key() == before
    for name, value in (
        ("preparing", True),
        ("cast_feedback", {"state": "failed", "message": "Receiver unavailable"}),
        ("library_copies", [{"id": "copy", "stage": "ready"}]),
        ("queue", [{"id": "a", "title": "Film", "contributor": "Ben"}]),
    ):
        before = key()
        state[name] = value
        snapshot.publish(state)
        assert key() != before, name


def test_event_key_changes_when_a_screen_joins_or_leaves_but_not_on_its_playhead():
    from portal import _Handler

    rows = []
    handler = SimpleNamespace(server=SimpleNamespace(
        status_peek=None, uploads=None, room=SimpleNamespace(seq=1), link_jobs=None,
        screens=SimpleNamespace(snapshot=lambda: [dict(r) for r in rows])))
    empty = _Handler._event_key(handler)
    rows.append({"id": "tv1", "name": "Lounge TV", "state": "playing", "position": 1})
    joined = _Handler._event_key(handler)
    assert joined != empty
    rows[0]["position"] = 9
    assert _Handler._event_key(handler) == joined
    rows.clear()
    assert _Handler._event_key(handler) == empty


def _json_status():
    return {"state": "PLAYING", "position": 12.5, "muted": False, "owner": None,
            "queue": [{"id": "a", "artwork": [{"url": "u", "w": 3}], "flags": {"x": 1}}],
            "devices": [{"name": "TV"}]}


def test_json_shaped_status_is_detached_without_generic_deepcopy(monkeypatch):
    def forbidden(value, *args):
        raise AssertionError("generic deepcopy used for a JSON-shaped tree")

    import status_clone
    monkeypatch.setattr(status_clone, "deepcopy", forbidden)
    snapshot = portal_status.PublishedStatus()
    state = _json_status()
    assert snapshot.publish(state) == 1
    assert snapshot.read()["queue"] == state["queue"]


def test_publish_and_read_never_share_nested_containers_with_caller_or_reader():
    snapshot = portal_status.PublishedStatus()
    state = _json_status()
    snapshot.publish(state)
    state["queue"][0]["artwork"][0]["w"] = 99
    state["devices"].append({"name": "late"})
    first = snapshot.read()
    assert first["queue"][0]["artwork"][0]["w"] == 3 and len(first["devices"]) == 1
    first["queue"][0]["flags"]["x"] = 5
    first["devices"].clear()
    second = snapshot.read()
    assert second["queue"][0]["flags"] == {"x": 1} and len(second["devices"]) == 1
    _version, peeked = snapshot.peek()
    assert peeked["queue"][0]["flags"] == {"x": 1}
    assert peeked is not state and peeked["queue"] is not state["queue"]


def test_non_json_values_are_still_deep_copied():
    inner = [1, 2]
    snapshot = portal_status.PublishedStatus()
    snapshot.publish({"pair": (inner, "x"), "tags": {"a", "b"}})
    inner.append(3)
    got = snapshot.read()
    assert got["pair"] == ([1, 2], "x") and got["tags"] == {"a", "b"}
    got["pair"][0].append(9)
    assert snapshot.read()["pair"][0] == [1, 2]


def test_unchanged_republish_neither_advances_nor_wakes_waiters():
    import threading
    snapshot = portal_status.PublishedStatus()
    version = snapshot.publish(_json_status())
    woke = []
    waiter = threading.Thread(target=lambda: woke.append(snapshot.wait_newer(version, 0.3)))
    waiter.start()
    assert snapshot.publish(_json_status()) == version
    waiter.join(5)
    assert woke == [version]
    changed = _json_status()
    changed["position"] = 13.0
    assert snapshot.publish(changed) == version + 1


def test_detach_matches_deepcopy_for_json_trees():
    from copy import deepcopy
    state = _json_status()
    assert portal_status._detach(state) == deepcopy(state)
    assert type(portal_status._detach(True)) is bool
    assert portal_status._detach({"d": {}, "l": []}) == {"d": {}, "l": []}


def test_event_key_wakes_for_peer_directory_changes():
    from portal import _Handler

    peers = []
    directory = SimpleNamespace(snapshot=lambda: [dict(row) for row in peers])
    handler = SimpleNamespace(server=SimpleNamespace(
        status_peek=None, uploads=None, room=SimpleNamespace(seq=1), link_jobs=None,
        peer_directory=directory))
    before = _Handler._event_key(handler)

    peers.append({"id": "a" * 32, "name": "Study node", "version": 1,
                  "compatible": True, "capabilities": ["room", "video-upload"],
                  "url": "http://192.168.1.25:8765/"})
    joined = _Handler._event_key(handler)
    assert joined != before, "a newly discovered mesh node must wake room SSE"

    peers[0]["url"] = "http://192.168.1.26:8765/"
    endpoint_changed = _Handler._event_key(handler)
    assert endpoint_changed != joined, "peer endpoint changes must reach connected rooms"

    peers[0]["capabilities"].append("remote-cast")
    capabilities_changed = _Handler._event_key(handler)
    assert capabilities_changed != endpoint_changed, "capability changes must reach connected rooms"

    peers.clear()
    assert _Handler._event_key(handler) != capabilities_changed, "peer removal must reach connected rooms"
