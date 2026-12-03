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
    real_deepcopy = portal_status.deepcopy

    def count_copy(value):
        copy_calls.append(value)
        return real_deepcopy(value)

    monkeypatch.setattr(portal_status, "deepcopy", count_copy)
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
