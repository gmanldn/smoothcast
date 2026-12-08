"""Portal command delivery does not require a desktop event loop."""
from concurrent.futures import ThreadPoolExecutor
import threading
from types import SimpleNamespace

import pytest

import portal_dispatch
from portal_errors import PortalRequestError


class Scheduler:
    def __init__(self, executor):
        self.executor = executor

    def idle_add(self, callback):
        return self.executor.submit(callback)

    def source_remove(self, token):
        return token.cancel()


def test_headless_owner_dispatch_preserves_thread_affinity(monkeypatch):
    def forbidden():
        pytest.fail("headless owner must not import GLib")

    monkeypatch.setattr(portal_dispatch, "_glib", forbidden)
    seen = []
    caller = threading.get_ident()

    def handle(operation, payload):
        seen.append((threading.get_ident(), operation, payload))
        return {"accepted": True}

    w = SimpleNamespace(_closing=False, _portal_handle=handle,
                        _publish_portal_status=lambda: None)
    with ThreadPoolExecutor(max_workers=1) as worker:
        result = portal_dispatch.dispatch(w, "command", {"id": "one"},
                                          scheduler=Scheduler(worker))
    assert result == {"accepted": True}
    assert len(seen) == 1
    assert seen[0][0] != caller
    assert seen[0][1:] == ("command", {"id": "one"})


def test_headless_dispatch_preserves_handler_error():
    def handle(_operation, _payload):
        raise PortalRequestError(403, "Not authorised")

    w = SimpleNamespace(_portal_handle=handle,
                        _publish_portal_status=lambda: None)
    with ThreadPoolExecutor(max_workers=1) as worker:
        with pytest.raises(PortalRequestError, match="Not authorised"):
            portal_dispatch.dispatch(w, "command", {}, scheduler=Scheduler(worker))


def test_cached_read_does_not_schedule_owner_work():
    def forbidden(_callback):
        pytest.fail("cached status must not wait on owner")

    w = SimpleNamespace(_closing=False,
                        _portal_status=SimpleNamespace(read=lambda: {"state": "PLAYING"}))
    assert portal_dispatch.dispatch(
        w, "status", {}, scheduler=SimpleNamespace(idle_add=forbidden)
    ) == {"state": "PLAYING"}


def test_bounded_owner_serializes_and_reclaims_cancelled_capacity():
    started = threading.Event()
    release = threading.Event()
    calls = []
    owner = portal_dispatch.BoundedOwnerScheduler(capacity=1)

    def first():
        started.set()
        assert release.wait(3)
        calls.append("first")
        return False

    try:
        running = owner.idle_add(first)
        assert started.wait(2)
        cancelled = owner.idle_add(lambda: calls.append("cancelled"))
        with pytest.raises(PortalRequestError, match="busy") as exc:
            owner.idle_add(lambda: False)
        assert exc.value.status == 503
        assert owner.source_remove(cancelled)
        assert cancelled.cancelled()
        waiting = owner.idle_add(lambda: calls.append("second"))
        release.set()
        running.result(timeout=2)
        waiting.result(timeout=2)
        assert calls == ["first", "second"]
    finally:
        release.set()
        assert owner.shutdown(2)


def test_bounded_owner_shutdown_cancels_queued_and_reports_running():
    started = threading.Event()
    release = threading.Event()
    owner = portal_dispatch.BoundedOwnerScheduler(capacity=2)

    def blocked():
        started.set()
        assert release.wait(3)

    try:
        running = owner.idle_add(blocked)
        assert started.wait(2)
        queued = owner.idle_add(lambda: pytest.fail("cancelled work ran"))
        assert not owner.shutdown(0)
        assert queued.cancelled()
        with pytest.raises(PortalRequestError, match="shutting down"):
            owner.idle_add(lambda: False)
        assert not owner.source_remove(running)
    finally:
        release.set()
        assert owner.shutdown(2)


def test_bounded_owner_survives_callback_failure_and_rejects_nested_dispatch():
    owner = portal_dispatch.BoundedOwnerScheduler()
    try:
        def nested():
            owner.idle_add(lambda: False)

        with pytest.raises(PortalRequestError, match="Nested"):
            owner.idle_add(nested).result(timeout=2)
        assert owner.idle_add(lambda: True).result(timeout=2) is True
    finally:
        assert owner.shutdown(2)


def test_portal_dispatch_uses_real_independent_owner(monkeypatch):
    def forbidden():
        pytest.fail("GLib is not available in headless mode")

    monkeypatch.setattr(portal_dispatch, "_glib", forbidden)
    caller = threading.get_ident()
    w = SimpleNamespace(_portal_handle=lambda _op, _payload: threading.get_ident(),
                        _publish_portal_status=lambda: None)
    owner = portal_dispatch.BoundedOwnerScheduler()
    try:
        result = portal_dispatch.dispatch(w, "command", {}, scheduler=owner)
        assert result != caller
    finally:
        assert owner.shutdown(2)

@pytest.mark.parametrize("operation,expected", [
    ("queue_remove", ["mutated", "published", "completed"]),
    ("queue_move", ["mutated", "published", "completed"]),
    ("queue_next", ["mutated", "published", "completed"]),
    ("queue_clear", ["mutated", "published", "completed"]),
    ("queue_add_key", ["mutated", "published", "completed"]),
    ("command", ["mutated", "completed", "published"]),
])
def test_queue_acknowledgement_follows_publication(monkeypatch, operation, expected):
    order = []
    original_event = threading.Event

    class ObservedEvent(original_event):
        def set(self):
            order.append("completed")
            super().set()

    monkeypatch.setattr(portal_dispatch, "threading", SimpleNamespace(Event=ObservedEvent))
    host = SimpleNamespace(_portal_handle=lambda *_: order.append("mutated") or "accepted",
                           _publish_portal_status=lambda: order.append("published"))
    scheduler = SimpleNamespace(idle_add=lambda callback: callback())
    assert portal_dispatch.dispatch(host, operation, {}, scheduler=scheduler) == "accepted"
    assert order == expected
