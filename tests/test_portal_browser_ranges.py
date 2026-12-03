"""Direct tests for portal_browser_ranges (#2822): authenticated poll/reply rendezvous.

The module is a poll/reply channel (GET poll, PUT reply) feeding a
BrowserRangeSource; it does not parse HTTP Range headers, so the "Range"
edge cases are the request/reply length handling.
"""
import io
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import portal_browser_ranges as pbr
from browser_range_source import BLOCK_BYTES
from growing_file import Cancelled

SID = "A" * 32
RID = "b" * 32
OWNER = "owner-key"


class FakeSession:
    def __init__(self, request=None, cancelled=False, accept=True):
        self.request = request
        self.cancelled = cancelled
        self.accept = accept
        self.polled = []
        self.replies = []

    def poll(self, owner):
        self.polled.append(owner)
        if self.cancelled:
            raise Cancelled()
        return self.request

    def reply(self, owner, rid, data):
        self.replies.append((owner, rid, data))
        return self.accept


class FakeRegistry:
    def __init__(self, session=None):
        self.session = session
        self.asked = []

    def get(self, owner, source_id):
        self.asked.append((owner, source_id))
        return self.session


class FakeHeaders(dict):
    def get(self, key, default=None):
        for k, v in self.items():
            if k.lower() == key.lower():
                return v
        return default


class FakeServer:
    def __init__(self, session, active=True):
        self.browser_ranges = FakeRegistry(session)
        self.active = active

    def _session_key(self, token):
        return OWNER if token else ""

    def session_key_active(self, key):
        return self.active


class FakeHandler:
    def __init__(self, session=None, *, authorized=True, compatible=True, throttled=False,
                 headers=None, body=b"", active=True):
        self.server = FakeServer(session, active)
        self.headers = FakeHeaders(headers or {})
        self.rfile = io.BytesIO(body)
        self._authorized_ok = authorized
        self._compatible = compatible
        self._throttled = throttled
        self.errors = []
        self.sent = []
        self.auth_calls = []

    def _cookie_token(self):
        return "tok"

    def _client_compatible(self):
        return self._compatible

    def _authorized(self, template, method, csrf=False):
        self.auth_calls.append((template, method, csrf))
        if not self._authorized_ok:
            self.errors.append((401, "Sign in"))
        return self._authorized_ok

    def _throttle(self, kind):
        return self._throttled

    def _error(self, code, message):
        self.errors.append((code, message))

    def _send(self, code, payload):
        self.sent.append((code, payload))


def poll(handler):
    return pbr.route(handler, "GET", f"/api/browser-source/{SID}/poll")


def reply(handler, rid=RID):
    return pbr.route(handler, "PUT", f"/api/browser-source/{SID}/{rid}")


def test_unrelated_and_malformed_paths_are_not_claimed():
    h = FakeHandler(FakeSession())
    for path in ("/api/other", "/api/browser-source/", f"/api/browser-source/{SID}",
                 f"/api/browser-source/{SID}/poll/x", f"/api/browser-source/short/poll",
                 f"/api/browser-source/{'!' * 32}/poll", f"/api/browser-source/{SID}/{'c' * 31}",
                 f"/api/browser-source/{SID}/{'c' * 33}", f"/x/api/browser-source/{SID}/poll",
                 f"/api/browser-source/{SID}/poll\n", "/api/browser-source/../../etc/passwd"):
        assert pbr.route(h, "GET", path) is False, path
    assert not h.errors and not h.sent


def test_wrong_method_is_405():
    for method, path in (("POST", f"/api/browser-source/{SID}/poll"),
                         ("PUT", f"/api/browser-source/{SID}/poll"),
                         ("GET", f"/api/browser-source/{SID}/{RID}"),
                         ("DELETE", f"/api/browser-source/{SID}/{RID}")):
        h = FakeHandler(FakeSession())
        assert pbr.route(h, method, path) is True
        assert h.errors[0][0] == 405 and not h.auth_calls


def test_unauthenticated_poll_and_reply_are_refused_before_lookup():
    for call in (poll, reply):
        session = FakeSession({"id": RID, "length": 3})
        h = FakeHandler(session, authorized=False, headers={"Content-Length": "3"}, body=b"abc")
        assert call(h) is True
        assert h.errors[0][0] == 401 and not h.sent
        assert h.server.browser_ranges.asked == [] and not session.polled and not session.replies


def test_authorization_uses_csrf_only_for_replies():
    h = FakeHandler(FakeSession())
    poll(h)
    assert h.auth_calls == [("/api/browser-source/{id}/poll", "GET", False)]
    h = FakeHandler(FakeSession({"id": RID, "length": 1}), headers={"Content-Length": "1"}, body=b"x")
    reply(h)
    assert h.auth_calls == [("/api/browser-source/{id}/{request}", "PUT", True)]


def test_incompatible_client_reply_stops_silently_without_reading():
    session = FakeSession({"id": RID, "length": 1})
    h = FakeHandler(session, compatible=False, headers={"Content-Length": "1"}, body=b"x")
    assert reply(h) is True
    assert not h.auth_calls and not session.replies and h.rfile.tell() == 0


def test_throttled_request_is_dropped():
    h = FakeHandler(FakeSession(), throttled=True)
    assert poll(h) is True
    assert not h.sent and h.server.browser_ranges.asked == []


def test_unknown_source_is_404_without_leaking_id_or_paths():
    for call in (poll, reply):
        h = FakeHandler(None, headers={"Content-Length": "1"}, body=b"x")
        call(h)
        assert h.errors == [(404, "Browser source unavailable")]
        assert SID not in h.errors[0][1] and "/" not in h.errors[0][1]
        assert h.server.browser_ranges.asked == [(OWNER, SID)]


def test_cancelled_source_is_404():
    h = FakeHandler(FakeSession(cancelled=True))
    poll(h)
    assert h.errors == [(404, "Browser source unavailable")]


def test_poll_returns_pending_request_or_none():
    req = {"id": RID, "start": 0, "length": 10}
    h = FakeHandler(FakeSession(req))
    poll(h)
    assert h.sent == [(200, {"ok": True, "request": req})]
    h = FakeHandler(FakeSession(None))
    poll(h)
    assert h.sent == [(200, {"ok": True, "request": None})]


def test_reply_without_matching_request_is_409():
    for pending in (None, {"id": "d" * 32, "length": 3}):
        session = FakeSession(pending)
        h = FakeHandler(session, headers={"Content-Length": "3"}, body=b"abc")
        reply(h)
        assert h.errors[0][0] == 409 and not session.replies and h.rfile.tell() == 0


def test_reply_accepts_exact_length_body():
    session = FakeSession({"id": RID, "length": 4})
    h = FakeHandler(session, headers={"Content-Length": "4"}, body=b"abcdEXTRA")
    reply(h)
    assert session.replies == [(OWNER, RID, b"abcd")]
    assert h.sent == [(200, {"ok": True})] and not h.errors


def test_reply_accepts_full_block():
    session = FakeSession({"id": RID, "length": BLOCK_BYTES})
    data = b"z" * BLOCK_BYTES
    h = FakeHandler(session, headers={"Content-Length": str(BLOCK_BYTES)}, body=data)
    reply(h)
    assert h.sent == [(200, {"ok": True})] and session.replies[0][2] == data


def test_reply_rejects_bad_content_length_values():
    session = FakeSession({"id": RID, "length": 3})
    bad = ["", "abc", "-3", "+3", "3.0", " 3", "3 ", "0x3", "1" * 7, "9" * 40, "٣"]
    for raw in bad:
        h = FakeHandler(session, headers={"Content-Length": raw}, body=b"abc")
        reply(h)
        assert h.errors and h.errors[0][0] == 400, raw
        assert h.rfile.tell() == 0
    h = FakeHandler(session, body=b"abc")  # missing header
    reply(h)
    assert h.errors[0][0] == 400
    assert not session.replies


def test_reply_rejects_chunked_transfer_encoding():
    session = FakeSession({"id": RID, "length": 3})
    h = FakeHandler(session, headers={"Content-Length": "3", "Transfer-Encoding": "chunked"}, body=b"abc")
    reply(h)
    assert h.errors[0][0] == 400 and not session.replies


def test_reply_rejects_zero_oversize_and_mismatched_lengths():
    cases = [(0, 3), (BLOCK_BYTES + 1, BLOCK_BYTES + 1), (2, 3), (4, 3), (999999, 3)]
    for declared, wanted in cases:
        session = FakeSession({"id": RID, "length": wanted})
        h = FakeHandler(session, headers={"Content-Length": str(declared)}, body=b"x" * 8)
        reply(h)
        assert h.errors[0][0] == 400, declared
        assert not session.replies and h.rfile.tell() == 0


def test_truncated_body_is_400():
    session = FakeSession({"id": RID, "length": 5})
    h = FakeHandler(session, headers={"Content-Length": "5"}, body=b"ab")
    reply(h)
    assert h.errors == [(400, "Incomplete range reply")] and not session.replies and not h.sent


def test_read_oserror_is_400():
    class Boom:
        def read(self, n):
            raise OSError("reset")

    session = FakeSession({"id": RID, "length": 5})
    h = FakeHandler(session, headers={"Content-Length": "5"})
    h.rfile = Boom()
    reply(h)
    assert h.errors == [(400, "Incomplete range reply")] and not session.replies


def test_expired_session_key_is_403_and_data_not_delivered():
    session = FakeSession({"id": RID, "length": 3})
    h = FakeHandler(session, headers={"Content-Length": "3"}, body=b"abc", active=False)
    reply(h)
    assert h.errors == [(403, "Session expired")] and not session.replies


def test_already_answered_reply_is_409():
    session = FakeSession({"id": RID, "length": 3}, accept=False)
    h = FakeHandler(session, headers={"Content-Length": "3"}, body=b"abc")
    reply(h)
    assert h.errors[0][0] == 409 and not h.sent
