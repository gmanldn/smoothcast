"""superquiz.local: claimed beside the house name, SuperQuiz only, port-80 redirect (#9466)."""
import json
import sys
import threading
import time
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import entry_name
import entry_redirect
import portal
import superquiz_name

BIND = "192.168.1.5"


class Zc:
    def __init__(self, *_):
        self.names, self.closed = [], False

    def register_service(self, info):
        self.names.append(info.server.rstrip("."))

    def unregister_service(self, info):
        self.names.remove(info.server.rstrip("."))

    def close(self):
        self.closed = True


def Info(type_, name, **kw):
    return SimpleNamespace(type=type_, name=name, **kw)


@pytest.fixture
def logged(monkeypatch):
    codes = []
    monkeypatch.setattr(superquiz_name.error_log, "log", lambda _m, **kw: codes.append(kw["code"]))
    return codes


def make(answers=(), clock=lambda: 0.0, port=666, ip=BIND):
    return superquiz_name.SuperQuizName(ip, port, resolve=lambda _zc: list(answers), clock=clock)


def test_a_free_name_is_published_at_the_room_address(logged):
    zc, name = Zc(), make()
    name.claim(zc, Info)
    name.claim(zc, Info)  # idempotent
    assert zc.names == ["superquiz.local"] and name.claimed
    assert name._info.addresses == [bytes([192, 168, 1, 5])] and name._info.port == 666
    name.withdraw(zc)
    assert zc.names == [] and not name.claimed and logged == []


def test_a_name_another_device_answers_for_is_left_alone_and_retried(logged):
    now, answers, zc = [0.0], ["192.168.1.77"], Zc()
    name = superquiz_name.SuperQuizName(BIND, 666, resolve=lambda _zc: list(answers), clock=lambda: now[0])
    name.claim(zc, Info)
    now[0] = superquiz_name.RETRY_S + 1
    name.claim(zc, Info)
    assert zc.names == [] and logged == ["entry.superquiz_conflict"]  # once, not per retry
    answers.clear()
    name.claim(zc, Info)  # still backing off
    assert zc.names == []
    now[0] += superquiz_name.RETRY_S + 1
    name.claim(zc, Info)
    assert zc.names == ["superquiz.local"]


def test_our_own_address_is_not_a_conflict_and_a_fallback_port_is_reported(logged):
    zc, name = Zc(), make([BIND], port=8765)
    name.claim(zc, Info)
    assert name.claimed and logged == ["entry.superquiz_port"]


def test_an_mdns_failure_never_escapes(logged):
    def broken(_zc):
        raise OSError("no multicast")

    name = superquiz_name.SuperQuizName(BIND, 666, resolve=broken)
    name.claim(Zc(), Info)
    assert not name.claimed and logged == ["entry.superquiz_failed"]


def test_the_name_follows_the_house_name_lease():
    quiz = make()
    entry = entry_name.EntryName(BIND, 666, zeroconf_factory=Zc, info_factory=Info, superquiz=quiz)
    entry.apply(True)
    zc = entry._zc
    entry._claim_superquiz()
    assert zc.names == ["smoothcast.local", "superquiz.local"]
    entry.apply(False)
    assert zc.names == [] and zc.closed and not quiz.claimed
    entry._claim_superquiz()  # a stale worker claims nothing
    assert not quiz.claimed


def test_the_retry_worker_publishes_it_without_blocking_apply(monkeypatch):
    monkeypatch.setattr(entry_name, "REDIRECT_RETRY_S", 0.01)
    entry = entry_name.EntryName(BIND, 666, redirect_factory=lambda *_: SimpleNamespace(active=True, close=lambda: None),
                                 superquiz=make())
    monkeypatch.setattr(entry, "_factories", lambda: (Zc, Info))
    try:
        entry.apply(True)
        deadline = time.monotonic() + 5
        while not entry._superquiz.claimed and time.monotonic() < deadline:
            time.sleep(0.01)
        assert entry._zc.names == ["smoothcast.local", "superquiz.local"]
    finally:
        entry.close()


@pytest.mark.parametrize("host", ["superquiz.local", "SuperQuiz.local:80"])
def test_port_80_redirects_to_the_room_port(host):
    head = f"GET / HTTP/1.1\r\nHost: {host}".encode("ascii")
    result = entry_redirect.response(head, "192.168.1.9", "smoothcast.local", 666)
    assert b"302 Found" in result and b"Location: http://superquiz.local:666/\r\n" in result


@pytest.mark.parametrize("host", ["superquiz.local.evil.test", "superquiz-2.local", "superquiz.local:666"])
def test_port_80_redirects_nothing_else(host):
    head = f"GET / HTTP/1.1\r\nHost: {host}".encode("ascii")
    assert b"Location:" not in entry_redirect.response(head, "192.168.1.9", "smoothcast.local", 666)


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr(portal.lan_guard, "is_lan_address", lambda _ip: True)
    dispatched = []
    instance = portal._PortalHTTPServer(("127.0.0.1", 0), "123456",
                                        lambda *a: dispatched.append(a), pin_required=False)
    thread = threading.Thread(target=instance.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    yield instance
    assert dispatched == []
    instance.shutdown()
    instance.server_close()
    thread.join(timeout=5)


def ask(server, method, path, host="superquiz.local:666", body=None, headers=None):
    connection = HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
    try:
        connection.request(method, path, body=body, headers={"Host": host, **(headers or {})})
        response = connection.getresponse()
        return response.status, response.read(), dict(response.headers)
    finally:
        connection.close()


def test_the_quiz_is_served_under_the_name_without_a_pin(server):
    status, _, headers = ask(server, "GET", "/?room=ABC123")
    assert status == 302 and headers["Location"] == "/superquiz/?room=ABC123"
    status, page, _ = ask(server, "GET", "/superquiz/")
    assert status == 200 and b"SuperQuiz" in page
    assert ask(server, "GET", "/superquiz/api/version")[0] == 200
    body, kind = json.dumps({"count": 1}), {"Content-Type": "application/json"}
    same = {**kind, "Origin": "http://superquiz.local:666"}
    assert ask(server, "POST", "/superquiz/api/questions", body=body, headers=same)[0] == 200
    for origin in ("http://smoothcast.local:666", "http://evil.test"):
        hostile = {**kind, "Origin": origin}
        assert ask(server, "POST", "/superquiz/api/questions", body=body, headers=hostile)[0] == 403


@pytest.mark.parametrize("method", ["GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"])
@pytest.mark.parametrize("path", [
    "/api/status", "/api/session", "/api/join", "/api/events", "/api/uploads/abc", "/api/command",
    "/api/sender/pair", "/api/mesh/nodes", "/mesh/file/abc", "/nodes", "/screen", "/join",
    "/superquizzical", "/manifest.webmanifest", "/sw.js"])
def test_nothing_else_answers_under_the_name(server, method, path):
    origin = {"Origin": "http://superquiz.local:666", "Content-Type": "application/json"}
    for host in ("superquiz.local", "superquiz.local:666", "SUPERQUIZ.LOCAL.:666"):
        assert ask(server, method, path, host=host, headers=origin)[0] == 404


def test_the_portal_keeps_its_other_names(server):
    port = server.server_address[1]
    status, page, _ = ask(server, "GET", "/", host=f"127.0.0.1:{port}")
    assert status == 200 and b"SmoothCast" in page
    assert ask(server, "GET", "/", host="evil.test")[0] == 400


def test_the_way_back_names_the_house_address_under_this_name():
    """"/" is SuperQuiz again under superquiz.local, so the page must not send Back there."""
    import superquiz_page_script_b as script

    assert r'if (/^superquiz\.local\.?$/.test(location.hostname))' in script.PART
    assert '"http://smoothcast.local" + (location.port ? ":" + location.port : "") + "/"' in script.PART
