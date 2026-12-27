"""The daemon-hosted room can copy a peer's file: it has no ``ui_async`` owner loop (#9318)."""
from __future__ import annotations

import threading

import headless_portal


def test_the_daemon_room_publishes_its_copy_receipts():
    import headless_owner
    host = headless_portal.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg={},
                                              save=lambda cfg: None)
    host._portal_copy_receipts = {"a": {"id": "a", "title": "Alpha", "stage": "waiting"}}
    assert [row["stage"] for row in host.status()["library_copies"]] == ["waiting"]


def test_a_copy_runs_without_a_desktop_dispatcher_and_reports_back(monkeypatch):
    import ui_async
    monkeypatch.setattr(ui_async, "_dispatcher", None)
    host = headless_portal.HeadlessPortalHost.__new__(headless_portal.HeadlessPortalHost)
    host._lock = threading.RLock()
    finished, seen, published = threading.Event(), [], []
    host._publish_portal_status = lambda: published.append(len(seen))

    def report(value):
        seen.append(value)
        finished.set()

    host._portal_run_async(lambda: "path", report, report)
    assert finished.wait(5) and seen == ["path"]
    finished.clear()
    error = OSError("gone")

    def work():
        raise error

    host._portal_run_async(work, report, report)
    assert finished.wait(5) and seen[-1] is error
    assert {0, 1} <= set(published), "the page never heard the copy start and end"
