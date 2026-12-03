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
