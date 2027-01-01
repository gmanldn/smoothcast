"""Web stash-and-update action for a dirty checkout (#2889, follow-up to #711); fake runner, no git."""
from __future__ import annotations

import json

import pytest

import portal_update_http
from test_portal import PortalRig


class FakeRunner:
    def __init__(self, result=None, dirty=("a.py", "b.py")):
        self.calls = []
        self.result = result
        self.dirty = list(dirty)

    def snapshot(self):
        return {"state": "blocked", "message": "dirty", "behind": 0, "can_update": False,
                "can_stash": bool(self.dirty), "dirty_files": list(self.dirty)}

    def stash_and_update(self, *, confirmed=False, play_confirmed=False):
        self.calls.append((confirmed, play_confirmed))
        if self.result is not None:
            return self.result
        if not confirmed:
            return {"ok": False, "needs_stash_confirmation": True, "files": self.dirty, "message": "stash?"}
        return {"ok": True, "message": "Updating.", "stashed": self.dirty}

    def apply(self, **_kw):  # pragma: no cover - must never run for stash_update
        raise AssertionError("apply must not be used")


class FakeHandler:
    headers = {"Content-Type": "application/json"}

    def __init__(self, body, host="127.0.0.1"):
        self.server = type("S", (), {"update_runner": FakeRunner()})()
        self.client_address = (host, 1)
        self._body_data = body
        self.sent = None

    def _authorized(self, *_a, **_k):
        return True

    def _throttle(self, *_a, **_k):
        return False

    def _body(self):
        return self._body_data

    def _send(self, status, payload):
        self.sent = (status, payload)

    def _error(self, status, message):
        self.sent = (status, {"error": message})


def _post(body, host="127.0.0.1", runner=None):
    h = FakeHandler(body, host)
    if runner is not None:
        h.server.update_runner = runner
    assert portal_update_http.route(h, "POST", "/api/update") is True
    return h


def test_unconfirmed_request_asks_and_names_the_files_without_stashing():
    h = _post({"action": "stash_update"})
    status, out = h.sent
    assert status == 200 and out["needs_stash_confirmation"] and out["files"] == ["a.py", "b.py"]
    assert h.server.update_runner.calls == [(False, False)]


@pytest.mark.parametrize("flag", ["yes", 1, "true", None, [True]])
def test_only_a_real_boolean_true_confirms(flag):
    h = _post({"action": "stash_update", "confirmed": flag})
    assert h.server.update_runner.calls == [(False, False)]


def test_confirmed_request_runs_the_stash_update():
    h = _post({"action": "stash_update", "confirmed": True})
    assert h.sent[0] == 200 and h.sent[1]["ok"] and h.server.update_runner.calls == [(True, False)]


def test_remote_caller_is_refused_and_runner_untouched():
    h = _post({"action": "stash_update", "confirmed": True}, host="192.0.2.7")
    assert h.sent[0] == 403 and h.server.update_runner.calls == []


def test_failure_is_a_409_with_the_runner_message():
    h = _post({"action": "stash_update", "confirmed": True},
              runner=FakeRunner({"ok": False, "message": "Your changes were restored."}))
    assert h.sent == (409, {"ok": False, "message": "Your changes were restored."})


def test_runner_without_the_action_is_a_409_not_a_crash():
    class Old:
        def snapshot(self):
            return {}
    h = _post({"action": "stash_update", "confirmed": True}, runner=Old())
    assert h.sent[0] == 409


def test_get_snapshot_exposes_can_stash_and_dirty_files():
    rig = PortalRig()
    try:
        rig.server.update_runner = FakeRunner()
        token, _csrf, _ = rig.server.create_session("Host", is_host=True)
        status, body, _ = rig.request("GET", "/api/update", cookie=f"sc_portal_session={token}",
                                      origin=f"http://{rig.host}")
        data = json.loads(body)
        assert status == 200 and data["can_stash"] is True and data["dirty_files"] == ["a.py", "b.py"]
    finally:
        rig.close()
