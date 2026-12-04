"""Direct tests for portal_room_access (#2821): host-only guest removal and sign-out."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import portal_room_access as pra


class FakeServer:
    def __init__(self, sessions):
        # token -> (participant_id, is_host)
        self.sessions = dict(sessions)
        self.revoked = []
        self.revoked_all = 0
        self.rotated = []

    def session_participant(self, token):
        entry = self.sessions.get(token)
        return entry[0] if entry else None

    def session_is_host(self, token):
        entry = self.sessions.get(token)
        return bool(entry and entry[1])

    def revoke_participant(self, pid):
        self.revoked.append(pid)
        return 1 if pid in {p for p, _ in self.sessions.values()} else 0

    def revoke_all(self):
        self.revoked_all += 1
        self.sessions.clear()
        return "9999"

    def pin_rotated(self, pin):
        self.rotated.append(pin)


class FakeHandler:
    def __init__(self, server, token):
        self.server = server
        self._token = token
        self.errors = []
        self.sent = []

    def _cookie_token(self):
        return self._token

    def _error(self, code, message):
        self.errors.append((code, message))

    def _send(self, code, payload):
        self.sent.append((code, payload))


def _call(body, token="h", sessions=None):
    server = FakeServer(sessions or {"h": ("host", True), "g": ("guest", False), "g2": ("guest2", False)})
    handler = FakeHandler(server, token)
    pra.respond(handler, body)
    return server, handler


def test_unauthenticated_is_401_and_changes_nothing():
    for token in (None, "", "nope"):
        server, h = _call({"op": "sign_out_all", "confirmed": True}, token=token)
        assert h.errors and h.errors[0][0] == 401
        assert not h.sent and server.revoked_all == 0 and not server.revoked


def test_guest_is_403_for_every_op():
    for body in ({"op": "remove", "participant_id": "guest2"},
                 {"op": "sign_out_all", "confirmed": True}, {}):
        server, h = _call(body, token="g")
        assert h.errors[0][0] == 403
        assert not h.sent and server.revoked_all == 0 and not server.revoked


def test_remove_guest_revokes_only_target():
    server, h = _call({"op": "remove", "participant_id": "guest"})
    assert server.revoked == ["guest"] and server.revoked_all == 0
    assert h.sent == [(200, {"ok": True, "removed": True})]


def test_remove_unknown_guest_reports_not_removed():
    server, h = _call({"op": "remove", "participant_id": "ghost"})
    assert h.sent == [(200, {"ok": True, "removed": False})]


def test_remove_malformed_ids_are_400():
    for pid in (None, 5, True, ["guest"], {"a": 1}, "", "x" * (pra.MAX_ID + 1)):
        server, h = _call({"op": "remove", "participant_id": pid})
        assert h.errors and h.errors[0][0] == 400, pid
        assert not server.revoked and not h.sent
    server, h = _call({"op": "remove"})
    assert h.errors[0][0] == 400 and not server.revoked


def test_remove_max_length_id_accepted():
    server, h = _call({"op": "remove", "participant_id": "x" * pra.MAX_ID})
    assert h.sent and h.sent[0][0] == 200


def test_host_cannot_remove_self():
    server, h = _call({"op": "remove", "participant_id": "host"})
    assert h.errors[0][0] == 400 and not server.revoked


def test_sign_out_all_requires_literal_true_confirmation():
    for confirmed in (None, False, 1, "true", "yes", [True]):
        server, h = _call({"op": "sign_out_all", "confirmed": confirmed})
        assert h.errors[0][0] == 400, confirmed
        assert server.revoked_all == 0 and not h.sent
    server, h = _call({"op": "sign_out_all"})
    assert h.errors[0][0] == 400 and server.revoked_all == 0


def test_sign_out_all_rotates_pin_and_never_leaks_it():
    server, h = _call({"op": "sign_out_all", "confirmed": True})
    assert server.revoked_all == 1 and server.rotated == ["9999"]
    assert h.sent == [(200, {"ok": True, "signed_out": True})]
    assert "9999" not in repr(h.sent)


def test_sign_out_all_tolerates_server_without_pin_rotated():
    class Bare(FakeServer):
        pin_rotated = None

    server = Bare({"h": ("host", True)})
    h = FakeHandler(server, "h")
    pra.respond(h, {"op": "sign_out_all", "confirmed": True})
    assert h.sent[0][0] == 200


def test_unknown_or_missing_op_is_400():
    for body in ({}, {"op": None}, {"op": "drop"}, {"op": ["remove"]}, {"op": {}}):
        server, h = _call(body)
        assert h.errors[0][0] == 400, body
        assert not server.revoked and server.revoked_all == 0


def test_panel_html_is_static_and_safe():
    html = pra.panel_html()
    assert html == pra.panel_html()
    assert 'id="roomAccessPanel"' in html and "hidden" in html
    assert "innerHTML" not in html and "insertAdjacentHTML" not in html
    assert "outerHTML" not in html and "document.write" not in html
    import re
    assert not re.search(r"\son[a-z]+=", html)  # no inline handlers
    assert "textContent" in html


# --- host lock/unlock (#2882, #2840, #2094) ---
import json

import participant_panel
import portal


def _locking_call(body, tmp_path, token="h"):
    server, handler = _call(body, token=token)
    return server, handler


def _srv(tmp_path):
    s = FakeServer({"h": ("host", True), "g": ("guest", False)})
    s.guest_policy_path = tmp_path / "room_policy.json"
    return s


def _run(server, body, token):
    h = FakeHandler(server, token)
    pra.respond(h, body)
    return h


def test_host_lock_unlock_status_roundtrip(tmp_path):
    srv = _srv(tmp_path)
    assert _run(srv, {"op": "status"}, "h").sent == [(200, {"ok": True, "locked": False})]
    assert _run(srv, {"op": "lock"}, "h").sent == [(200, {"ok": True, "locked": True})]
    assert json.loads(srv.guest_policy_path.read_text())["locked"] is True
    assert _run(srv, {"op": "status"}, "h").sent[0][1]["locked"] is True
    assert _run(srv, {"op": "unlock"}, "h").sent[0][1]["locked"] is False
    assert json.loads(srv.guest_policy_path.read_text())["locked"] is False


def test_guest_and_anonymous_cannot_lock(tmp_path):
    srv = _srv(tmp_path)
    for op in ("lock", "unlock", "status"):
        assert _run(srv, {"op": op}, "g").errors[0][0] == 403
        assert _run(srv, {"op": op}, None).errors[0][0] == 401
    assert not srv.guest_policy_path.exists()


def test_lock_keeps_default_role_and_recovers_corrupt_policy(tmp_path):
    srv = _srv(tmp_path)
    srv.guest_policy_path.write_text(json.dumps({"default_role": "contributor", "locked": False}))
    role = participant_panel.Policy(srv.guest_policy_path).default_role
    _run(srv, {"op": "lock"}, "h")
    assert participant_panel.Policy(srv.guest_policy_path).default_role == role
    srv.guest_policy_path.write_text("{corrupt")
    assert _run(srv, {"op": "status"}, "h").sent[0][1]["locked"] is True   # fail closed, visible
    _run(srv, {"op": "unlock"}, "h")
    assert participant_panel.Policy(srv.guest_policy_path).locked is False


def test_lock_write_is_atomic_via_replace_bytes(tmp_path, monkeypatch):
    import store
    srv = _srv(tmp_path)
    calls = []
    real = store.replace_bytes
    monkeypatch.setattr(store, "replace_bytes", lambda *a, **k: (calls.append(a), real(*a, **k))[1])
    _run(srv, {"op": "lock"}, "h")
    assert len(calls) == 1 and not list(tmp_path.glob(".*tmp*"))

    def boom(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(store, "replace_bytes", boom)
    h = _run(srv, {"op": "unlock"}, "h")
    assert h.errors[0][0] == 500
    assert json.loads(srv.guest_policy_path.read_text())["locked"] is True   # unchanged


def test_lock_takes_effect_on_next_join_without_restart(tmp_path):
    real = portal._PortalHTTPServer(("127.0.0.1", 0), "234567", lambda *_a: {})
    try:
        real.guest_policy_path = tmp_path / "room_policy.json"
        real.create_session("Early")
        token, _c, host = real.create_session("Host", is_host=True)
        real._sessions[real._session_key(token)].is_host = True   # as the login path does
        h = _H(real, token, host)
        pra.respond(h, {"op": "lock"})
        assert h.sent and not h.errors, h.errors
        import pytest
        with pytest.raises(portal.PortalRequestError) as err:
            real.create_session("Late")
        assert err.value.status == 403 and err.value.code == "room.locked"
        h = _H(real, token, host)
        pra.respond(h, {"op": "unlock"})
        assert h.sent, h.errors
        real.create_session("Later")
    finally:
        real.server_close()


class _H(FakeHandler):
    def __init__(self, server, token, _host):
        super().__init__(server, token)
        self.sent = []


def test_people_copy_is_the_same_host_only_control_under_people():
    """#3554: People offers Remove guest and Sign everyone out with Settings' gate,
    route and confirm; only the element ids differ, so both copies coexist."""
    import portal
    import portal_room_access as access
    people, settings = access.people_html(), access._PANEL
    assert people == settings.replace("roomAccess", "peopleAccess")
    assert "roomAccess" not in people and "__ID__" not in people + settings
    for needed in ('room.can_rename===true', 'box.hidden=!host', '"/api/room/access"',
                   'op:"remove"', 'op:"sign_out_all",confirmed:true', 'confirm("Sign everyone out?'):
        assert needed in people
    page = portal._HTML
    people_panel = page[page.index('<section id="peoplePanel"'):page.index('<section id="advancedPanel"')]
    assert 'id="peopleAccessPanel" class="preference-map" hidden' in people_panel
    assert page.count('id="roomAccessPanel"') == 1 and page.index('id="roomAccessPanel"') > page.index('id="advancedPanel"')
