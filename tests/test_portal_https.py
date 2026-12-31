"""The room over HTTPS beside plain HTTP, on real loopback connections (#340)."""
import http.client
import json
import os
import shutil
import socket
import ssl
import time
from pathlib import Path

import pytest

import headless_owner
import headless_portal as hp
import paths
import portal_https
import settings

PIN = "246810"
FILES = Path(__file__).resolve().parent / "fixtures" / "room_https"
NAME = "tv.home.test"
SESSION = "sc_portal_session"
LOOK_UP = portal_https._look_up      # the fixture below replaces it


def put(where, cert="cert.pem", key="key.pem"):
    where.mkdir(exist_ok=True)
    for source, target in ((cert, "cert.pem"), (key, "key.pem")):
        shutil.copyfile(FILES / source, where / target)
        os.chmod(where / target, 0o600)
    return where


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "config_dir", lambda: tmp_path)
    monkeypatch.setenv("SMOOTHCAST_HTTPS_PORT", "0")
    monkeypatch.setattr(portal_https, "_look_up", lambda *_args: None)  # no name lookups from a test
    return tmp_path / "https"


@pytest.fixture
def start(folder):
    rooms = []

    def begin(cfg=None):
        room = hp.HostedPortal(hp.HeadlessPortalHost(
            headless_owner.HeadlessOwner(), cfg={"portal_https": True} if cfg is None else cfg,
            save=lambda cfg: None), ("127.0.0.1", 0), PIN)
        rooms.append(room)
        return room
    yield begin
    for room in rooms:
        room.close()


def trusting(cert="cert.pem"):
    context = ssl.create_default_context(cafile=str(FILES / cert))
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    return context


def dial(room, name=NAME, cert="cert.pem", strict=False):
    raw = socket.create_connection(("127.0.0.1", room.secure.port), timeout=10)
    try:
        return trusting(cert).wrap_socket(raw, server_hostname=name, suppress_ragged_eofs=not strict)
    except BaseException:
        raw.close()
        raise


def call(room, method, path, body=None, *, secure=True, cookie="", csrf="", origin=None, host=None):
    port = room.secure.port if secure else room.port
    host = host or (f"{NAME}:{port}" if secure else f"127.0.0.1:{port}")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    if secure:
        conn.sock = dial(room)
    head = {"Host": host, "Origin": origin or f"http{'s' if secure else ''}://{host}", "Content-Type": "application/json",
            "Cookie": cookie, "X-CSRF-Token": csrf}
    conn.request(method, path, json.dumps(body) if body is not None else None, head)
    reply = conn.getresponse()
    data = reply.read()
    conn.close()
    return reply.status, data, reply.headers


def join(room, **where):
    status, data, headers = call(room, "POST", "/api/login", {"pin": PIN, "name": "Ana"}, **where)
    assert status == 200, data
    return headers["Set-Cookie"], json.loads(data)["csrf"]


# Off, and refusing to start -----------------------------------------------------------------

@pytest.mark.parametrize(("cfg", "env", "wanted"), [
    ({}, {}, False), ({"portal_https": "yes"}, {}, False), ({"portal_https": True}, {}, True),
    ({"portal_https": True}, {"SMOOTHCAST_HTTPS": "0"}, False), ({}, {"SMOOTHCAST_HTTPS": "1"}, True)])
def test_off_until_the_host_turns_it_on(cfg, env, wanted):
    assert settings.https_wanted(cfg, env) is wanted


def test_a_certificate_alone_switches_nothing_on(start, folder):
    put(folder)
    assert start({}).secure is None


@pytest.mark.parametrize(("cert", "key", "why"), [
    ("expired.pem", "key.pem", "has expired"), ("future.pem", "key.pem", "not valid yet"),
    ("cert.pem", "other-key.pem", "does not belong"), ("cert.pem", "locked-key.pem", "without a password"),
    ("README.md", "key.pem", "PEM files"), ("wildcard.pem", "key.pem", "does not cover")])
def test_a_bad_certificate_keeps_https_shut_and_the_room_open(start, folder, cert, key, why):
    put(folder, cert, key)
    room = start()
    assert room.secure is None and why in room.server.secure_problem
    cookie, _csrf = join(room, secure=False)
    status, data, _headers = call(room, "GET", "/api/settings", secure=False, cookie=cookie.split(";")[0])
    told = json.loads(data)["settings"]["https"]
    assert status == 200 and told == {"on": False, "url": None, "problem": room.server.secure_problem}


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits do not exist on Windows")
def test_a_key_others_can_read_is_refused(start, folder):
    os.chmod(put(folder) / "key.pem", 0o644)
    assert "readable by other users" in (start().secure or start().server).secure_problem


def test_a_missing_folder_says_what_to_put_where(start, folder):
    problem = start().server.secure_problem
    assert str(folder) in problem and "cert.pem" in problem


def test_a_busy_port_leaves_the_room_alone(start, folder, monkeypatch):
    put(folder)
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        monkeypatch.setenv("SMOOTHCAST_HTTPS_PORT", str(taken.getsockname()[1]))
        room = start()
        assert room.secure is None and "could not use port" in room.server.secure_problem
    join(room, secure=False)


def test_the_name_comes_from_the_certificate_or_the_host(folder):
    put(folder, "wildcard.pem")
    assert portal_https.load(folder, "192.168.1.5", "TV.home.test.").names == ("tv.home.test",)
    put(folder, "address.pem")
    assert portal_https.load(folder, "127.0.0.2").name == "127.0.0.2"
    with pytest.raises(portal_https.Refused, match="does not cover 192.168.1.5"):
        portal_https.load(folder, "192.168.1.5")


# Serving ------------------------------------------------------------------------------------

def test_one_room_two_addresses_two_sign_ins(start, folder):
    put(folder)
    room = start()
    secure, csrf = join(room)
    plain, _csrf = join(room, secure=False)
    assert secure.startswith("__Host-") and all(
        f"; {flag}" in secure for flag in ("Secure", "HttpOnly", "SameSite=Strict", "Path=/"))
    assert plain.startswith(SESSION + "=") and "Secure" not in plain
    mine, other = secure.split(";")[0], plain.split(";")[0]
    assert call(room, "GET", "/api/status", cookie=mine)[0] == 200
    assert call(room, "GET", "/api/status", cookie=other)[0] == 401      # a browser sends it here too
    assert call(room, "GET", "/api/status", cookie=mine, secure=False)[0] == 401
    assert call(room, "GET", "/api/status", cookie=other, secure=False)[0] == 200
    assert len(room.server.room.snapshot("")["participants"]) == 2
    assert call(room, "GET", "/", cookie=mine)[2]["Strict-Transport-Security"] is None
    assert csrf


@pytest.mark.parametrize("origin", ["http://{host}", "https://evil.example", "https://tv.home.test", "https://{plain}", "null"])
def test_only_the_https_page_itself_may_change_the_room(start, folder, origin):
    put(folder)
    room = start()
    host = f"{NAME}:{room.secure.port}"
    asked = origin.format(host=host, plain=f"127.0.0.1:{room.port}")
    assert call(room, "POST", "/api/login", {"pin": PIN, "name": "Eve"}, origin=asked)[0] in (400, 403)
    assert call(room, "POST", "/api/login", {"pin": PIN, "name": "Eve"}, host="evil.example")[0] in (400, 403)
    plain = f"127.0.0.1:{room.port}"
    assert call(room, "POST", "/api/login", {"pin": PIN, "name": "Eve"}, secure=False, origin=f"https://{plain}")[0] in (400, 403)


def test_the_invitation_matches_how_the_page_was_opened(start, folder):
    put(folder)
    room = start()
    url = f"https://{NAME}:{room.secure.port}/"
    over = json.loads(call(room, "GET", "/join-info.json")[1])
    assert over == {"url": url, "direct_url": None, "secure_url": url}
    status, picture, headers = call(room, "GET", "/join-qr.png?url=" + url)
    assert status == 200 and headers["Content-Type"] == "image/png" and picture.startswith(b"\x89PNG")
    plain = json.loads(call(room, "GET", "/join-info.json", secure=False)[1])
    assert plain["secure_url"] == url and plain["url"] is None           # a loopback room invites nobody
    assert call(room, "GET", "/join-qr.png?url=" + url, secure=False)[0] == 409


def test_live_updates_stay_open_and_notice_a_closed_phone(start, folder):
    put(folder)
    room = start()
    cookie = join(room)[0].split(";")[0]
    line = dial(room)
    line.sendall(f"GET /api/events HTTP/1.1\r\nHost: {NAME}:{room.secure.port}\r\nCookie: {cookie}\r\n\r\n".encode())
    seen = b""
    while b"event:" not in seen:
        seen += line.recv(65536)
    line.settimeout(1.5)
    with pytest.raises(TimeoutError):       # an ended stream would answer b"" at once
        while line.recv(65536):
            pass
    streams = room.server._event_streams
    assert sum(streams.values()) == 1
    line.close()
    until = time.monotonic() + 4            # long before the next ping would find out
    while sum(streams.values()) and time.monotonic() < until:
        time.sleep(0.02)
    assert sum(streams.values()) == 0


def test_a_whole_reply_ends_properly(start, folder):
    put(folder)
    room = start()
    with dial(room, strict=True) as line:
        line.sendall(f"GET /api/config HTTP/1.1\r\nHost: {NAME}:{room.secure.port}\r\n\r\n".encode())
        got = b""
        while part := line.recv(65536):     # a connection cut without a goodbye raises SSLEOFError
            got += part
    assert got.startswith(b"HTTP/1.1 200")


def test_an_unused_connection_is_let_go_quietly(start, folder, capfd):
    put(folder)
    room = start()
    for _ in range(5):
        dial(room).close()
    assert call(room, "GET", "/api/config")[0] == 200
    assert "Exception" not in capfd.readouterr().err


def test_silent_and_plain_callers_do_not_hold_up_the_others(start, folder, monkeypatch):
    monkeypatch.setattr(portal_https, "HANDSHAKE_SECONDS", 0.5)
    put(folder)
    room = start()
    silent = [socket.create_connection(("127.0.0.1", room.secure.port), timeout=5) for _ in range(5)]
    rude = socket.create_connection(("127.0.0.1", room.secure.port), timeout=5)
    rude.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
    begun = time.monotonic()
    assert call(room, "GET", "/api/config")[0] == 200
    assert time.monotonic() - begun < 0.5
    assert b"HTTP/1.1" not in rude.recv(4096)       # nothing of the room in clear text
    for line in silent:
        assert line.recv(1) == b""                  # let go after the handshake limit
        line.close()
    rude.close()


# Renewal and expiry while running -----------------------------------------------------------

def test_a_renewed_certificate_is_used_without_a_restart(start, folder):
    put(folder)
    room = start()
    put(folder, "renewed.pem")
    room.secure._next_check = 0.0
    with dial(room, "new.home.test", "renewed.pem"):
        assert room.secure.url == f"https://new.home.test:{room.secure.port}/"
    assert not room.server.host_allowed(f"{NAME}:{room.secure.port}")


def test_a_broken_renewal_keeps_the_old_one_and_says_so(start, folder):
    put(folder)
    room = start()
    put(folder, "expired.pem")
    room.secure._next_check = 0.0
    assert call(room, "GET", "/api/config")[0] == 200
    assert "was not used" in room.secure.state()["problem"] and room.secure.state()["on"]


def test_an_expired_certificate_ends_https_not_the_room(start, folder):
    put(folder)
    room = start()
    room.secure._wall = lambda: room.secure.certificate.not_after + 1
    with pytest.raises(OSError):
        dial(room)
    assert room.secure.state() == {"on": False, "url": None, "problem": "The certificate has expired. Renew it to keep using HTTPS."}
    assert "secure_url" not in json.loads(call(room, "GET", "/join-info.json", secure=False)[1])


def test_a_name_that_leads_elsewhere_is_named(start, folder, monkeypatch):
    put(folder)
    room = start()
    for found, said in ((["192.168.9.9"], "does not lead to this computer yet"), (["127.0.0.1"], "")):
        monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, found=found: [(2, 1, 6, "", (ip, 0)) for ip in found])
        room.secure.lookup_problem = ""
        LOOK_UP(room.secure, "127.0.0.1", None)
        assert said in room.secure.state()["problem"] and bool(said) is bool(room.secure.state()["problem"])


def test_it_stops_with_the_room(folder):
    put(folder)
    room = hp.HostedPortal(hp.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg={"portal_https": True},
                                                 save=lambda cfg: None), ("127.0.0.1", 0), PIN)
    port = room.secure.port
    room.close()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=2)
