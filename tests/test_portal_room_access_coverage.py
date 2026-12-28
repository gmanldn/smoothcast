"""Dispatch-order and panel composition for host room access (#2156, #2094)."""
from __future__ import annotations

import pytest

import portal_room_access as pra
import portal_room_lock


class Server:
    def __init__(self, host=True, session=True):
        self.host, self.session = host, session
        self.calls = []

    def session_participant(self, token):
        self.calls.append(("participant", token))
        return "me" if self.session else None

    def session_is_host(self, token):
        self.calls.append(("host", token))
        return self.host

    def revoke_participant(self, pid):
        self.calls.append(("revoke", pid))
        return 2

    def revoke_all(self):
        self.calls.append(("revoke_all",))
        return "1234"


class Handler:
    def __init__(self, server):
        self.server, self.errors, self.sent = server, [], []

    def _cookie_token(self):
        return "tok"

    def _error(self, code, msg):
        self.errors.append((code, msg))

    def _send(self, code, payload):
        self.sent.append((code, payload))


def run(body, **kw):
    h = Handler(Server(**kw))
    pra.respond(h, body)
    return h


@pytest.mark.parametrize("op", portal_room_lock.OPS)
def test_lock_ops_are_delegated_to_room_lock_after_host_check(monkeypatch, op):
    seen = []
    monkeypatch.setattr(portal_room_lock, "respond", lambda handler, o: seen.append(o))
    run({"op": op})
    assert seen == [op]


@pytest.mark.parametrize("op", portal_room_lock.OPS)
def test_lock_ops_never_reach_lock_module_for_guests_or_expired(monkeypatch, op):
    monkeypatch.setattr(portal_room_lock, "respond",
                        lambda *a: pytest.fail("guest reached lock handler"))
    assert run({"op": op}, host=False).errors[0][0] == 403
    assert run({"op": op}, session=False).errors[0][0] == 401


def test_expired_session_short_circuits_before_host_check():
    h = run({"op": "remove", "participant_id": "x"}, session=False)
    assert h.errors == [(401, "Session expired")]
    assert ("host", "tok") not in h.server.calls


def test_remove_reports_count_as_boolean_and_boundary_length():
    h = run({"op": "remove", "participant_id": "a"})
    assert h.sent == [(200, {"ok": True, "removed": True})]
    assert ("revoke", "a") in h.server.calls


def test_sign_out_without_rotation_hook_attribute_at_all():
    h = run({"op": "sign_out_all", "confirmed": True})
    assert h.sent == [(200, {"ok": True, "signed_out": True})]
    assert ("revoke_all",) in h.server.calls


def test_panel_html_is_static_panel_plus_lock_panel_and_script_safe():
    html = pra.panel_html()
    assert html == pra._PANEL + portal_room_lock.panel_html()
    assert 'id="roomAccessPanel"' in html and 'id="roomLockPanel"' in html
    assert 'id="roomAccessPanel" class="preference-map" hidden' in html
    assert html.count("<script") == html.count("</script>") == 2
    assert "http://" not in html and "https://" not in html
