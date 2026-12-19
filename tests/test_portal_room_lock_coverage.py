"""Persistence, recovery and HTTP responder paths of portal_room_lock (#3116)."""
from __future__ import annotations

import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_room_lock as lock


class Handler:
    def __init__(self, server):
        self.server, self.sent, self.errors = server, [], []

    def _send(self, status, body):
        self.sent.append((status, body))

    def _error(self, status, message):
        self.errors.append((status, message))


@pytest.fixture
def server(tmp_path):
    return SimpleNamespace(guest_policy_path=tmp_path / "guests.json")


def stored(server):
    return json.loads(server.guest_policy_path.read_text("utf-8"))


def test_missing_policy_is_open_and_toggle_flips_and_persists(server):
    assert lock.is_locked(server) is False
    assert lock.toggle(server) is True and lock.is_locked(server) is True
    assert stored(server) == {"default_role": "viewer", "locked": True}
    assert lock.toggle(server) is False and stored(server)["locked"] is False


def test_write_lock_keeps_stored_default_role(server):
    server.guest_policy_path.write_text(json.dumps({"default_role": "controller", "locked": False}), "utf-8")
    lock.write_lock(server, True)
    assert stored(server) == {"default_role": "controller", "locked": True}
    lock.write_lock(server, 0)                       # truthiness coerced to a real boolean
    assert stored(server)["locked"] is False


@pytest.mark.parametrize("raw", [b"{not json", b"[]", b"\xff\xfe", b"null"])
def test_corrupt_policy_reads_locked_and_host_can_recover_by_unlocking(server, raw):
    server.guest_policy_path.write_bytes(raw)
    assert lock.is_locked(server) is True            # fail closed
    lock.write_lock(server, False)
    assert lock.is_locked(server) is False and stored(server)["default_role"] == "viewer"


def test_non_boolean_locked_value_stays_locked(server):
    server.guest_policy_path.write_text(json.dumps({"locked": "no"}), "utf-8")
    assert lock.is_locked(server) is True


@pytest.mark.parametrize("op,locked", [("lock", True), ("unlock", False), ("status", False)])
def test_respond_ops(server, op, locked):
    h = Handler(server)
    lock.respond(h, op)
    assert h.sent == [(200, {"ok": True, "locked": locked})] and h.errors == []
    assert server.guest_policy_path.exists() is (op != "status")      # status never writes


def test_status_reports_without_changing_a_locked_room(server):
    lock.write_lock(server, True)
    before = server.guest_policy_path.read_bytes()
    h = Handler(server)
    lock.respond(h, "status")
    assert h.sent == [(200, {"ok": True, "locked": True})]
    assert server.guest_policy_path.read_bytes() == before


def test_respond_reports_save_failure_without_claiming_success(server, monkeypatch):
    import store

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(store, "replace_bytes", boom)
    h = Handler(server)
    lock.respond(h, "lock")
    assert h.sent == [] and h.errors == [(500, "Could not save the room lock. Try again.")]


def test_ops_and_panel_are_consistent():
    assert lock.OPS == ("lock", "unlock", "status")
    html = lock.panel_html()
    assert html.lstrip().startswith("<section") and "/api/room/access" in html
    for op in ("status", "unlock", "lock"):
        assert op in html
    assert 'id="roomLockToggle"' in html and "aria-live" in html and "hidden" in html
