"""Desktop host lock/unlock control (#2887, #2882) through the GTK-free seam."""
from types import SimpleNamespace

import pytest

import cast_portal_host
import participant_panel
import portal_room_lock


class Button:
    def __init__(self, label="Lock room"):
        self.label, self.sensitive = label, True

    def get_label(self):
        return self.label

    def set_label(self, text):
        self.label = text

    def set_sensitive(self, value):
        self.sensitive = value


@pytest.fixture
def host(tmp_path, monkeypatch):
    server = SimpleNamespace(guest_policy_path=tmp_path / "room_policy.json")
    toasts = []
    window = SimpleNamespace(_portal=SimpleNamespace(server=server), _closing=False,
                             portal_lock_button=Button(),
                             toast=lambda text, error=False: toasts.append((text, error)))

    def inline(work, done=None, failed=None, **_kw):
        try:
            result = work()
        except Exception as exc:  # noqa: BLE001 - mirrors the job runner
            failed and failed(str(exc))
        else:
            done and done(result)
        return True

    monkeypatch.setattr(cast_portal_host.Async, "run", staticmethod(inline))
    return cast_portal_host.PortalHostController(window), window, server, toasts


def test_toggle_locks_then_unlocks_and_updates_label(host):
    controller, window, server, toasts = host
    controller._portal_toggle_lock()
    assert participant_panel.Policy(server.guest_policy_path).locked is True
    assert window.portal_lock_button.label == "Unlock room" and window.portal_lock_button.sensitive
    controller._portal_toggle_lock()
    assert participant_panel.Policy(server.guest_policy_path).locked is False
    assert window.portal_lock_button.label == "Lock room"
    assert [error for _, error in toasts] == [False, False]


def test_sync_reflects_lock_written_elsewhere(host):
    controller, window, server, _ = host
    portal_room_lock.write_lock(server, True)  # e.g. the web toggle
    controller._sync_room_lock()
    assert window.portal_lock_button.label == "Unlock room"


def test_corrupt_policy_fails_closed_and_unlock_recovers(host):
    controller, window, server, _ = host
    server.guest_policy_path.write_text("{not json")
    controller._sync_room_lock()
    assert window.portal_lock_button.label == "Unlock room"  # corrupt policy fails closed
    controller._portal_toggle_lock()
    assert portal_room_lock.is_locked(server) is False


def test_no_portal_toasts_error_and_changes_nothing(host):
    controller, window, server, toasts = host
    window._portal = None
    controller._portal_toggle_lock()
    controller._sync_room_lock()
    assert toasts == [("The shared room is not running", True)]
    assert not server.guest_policy_path.exists()


def test_write_failure_reenables_button_and_reports(host, monkeypatch):
    controller, window, _server, toasts = host

    def boom(_server):
        raise OSError("disk")

    monkeypatch.setattr(portal_room_lock, "toggle", boom)
    controller._portal_toggle_lock()
    assert window.portal_lock_button.sensitive
    assert toasts == [("Could not change the room lock. Try again.", True)]


def test_rejected_job_reenables_button(host, monkeypatch):
    controller, window, server, toasts = host
    monkeypatch.setattr(cast_portal_host.Async, "run", staticmethod(lambda *a, **k: False))
    controller._portal_toggle_lock()
    assert window.portal_lock_button.sensitive and toasts[-1][1] is True
    assert not server.guest_policy_path.exists()


def test_stale_result_ignored_after_room_replaced(host):
    controller, window, server, _ = host
    window._portal = SimpleNamespace(server=object())
    controller._show_room_lock(server, True)
    assert window.portal_lock_button.label == "Lock room"
