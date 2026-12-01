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
