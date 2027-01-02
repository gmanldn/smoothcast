"""http://localhost:PORT reaches the daemon's LAN-bound room, never another program's (#4075)."""
import http.client
import ipaddress
import json
import socket
from types import SimpleNamespace

import pytest

import headless_owner
import headless_portal as hp
import portal_loopback

PIN = "246810"
LAN = "127.0.0.2"  # stands in for the private LAN address; distinct from 127.0.0.1


def _lan_stand_in_available() -> bool:
    try:
        with socket.socket() as probe:
            probe.bind((LAN, 0))
        return True
    except OSError:
        return False


needs_lan_stand_in = pytest.mark.skipif(not _lan_stand_in_available(),
                                        reason="127.0.0.2 is not a local address here (Linux has it)")


def _call(addr, port, method, path, body=None, cookie="", host_name=None):
    conn = http.client.HTTPConnection(addr, port, timeout=10)
    host = f"{host_name or addr}:{port}"
    head = {"Host": host, "Origin": f"http://{host}", "Content-Type": "application/json",
            **({"Cookie": cookie} if cookie else {})}
    conn.request(method, path, json.dumps(body) if body is not None else None, head)
    reply = conn.getresponse()
    data = json.loads(reply.read() or b"{}")
    conn.close()
    return reply.status, data, reply.getheader("Set-Cookie", "")


def _serve(port=0):
    owner = headless_owner.HeadlessOwner()
    return owner, hp.HostedPortal(hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None),
                                  (LAN, port), PIN)


@needs_lan_stand_in
def test_localhost_and_lan_address_reach_the_same_room():
    owner, served = _serve()
    try:
        assert served.loopback_notice is None
        assert any(m.server_address[0] == "127.0.0.1" for m in served.loopback)
        status, _data, cookie = _call("127.0.0.1", served.port, "POST", "/api/login",
                                      {"pin": PIN, "name": "Host"}, host_name="localhost")
        assert status == 200
        cookie = cookie.split(";", 1)[0]
        owner.handle("queue.add", {"media": "/m/a.wav"})
        served.publish()
        # The session minted over localhost is valid on the LAN address: one room, one state.
        status, lan, _ = _call(LAN, served.port, "GET", "/api/status", cookie=cookie)
        assert status == 200 and lan["state"]["queue_total"] == 1
        status, local, _ = _call("127.0.0.1", served.port, "GET", "/api/status", cookie=cookie,
                                 host_name="localhost")
        assert status == 200 and local["state"]["queue_total"] == 1
        assert local["state"]["loopback_notice"] is None
        # Browsers give the microphone to that address, so /screen may name it.
        assert _call(LAN, served.port, "GET", "/join-info.json")[1]["local_url"] == f"http://127.0.0.1:{served.port}/"
        # A foreign Host name on the loopback listener is still refused (DNS rebinding guard).
        status, _data, _ = _call("127.0.0.1", served.port, "GET", "/api/status", cookie=cookie,
                                 host_name="evil.example")
        assert status != 200
    finally:
        served.close()
    for mirror in served.loopback:
        assert mirror.socket.fileno() == -1  # closed with the room


@needs_lan_stand_in
def test_busy_localhost_degrades_with_one_message_and_is_not_taken(capsys):
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    port = blocker.getsockname()[1]
    try:
        _owner, served = _serve(port)
        try:
            assert served.port == port
            expected = (f"localhost:{port} is in use by another program; "
                        f"open http://{LAN}:{port}/ instead")
            assert served.loopback_notice == expected
            assert served.host.status()["loopback_notice"] == expected
            assert expected in capsys.readouterr().err
            assert all(m.server_address[0] != "127.0.0.1" for m in served.loopback)
            status, _data, _ = _call(LAN, port, "POST", "/api/login", {"pin": PIN, "name": "Guest"})
            assert status == 200  # the LAN room is unaffected
            assert "local_url" not in _call(LAN, port, "GET", "/join-info.json")[1]
        finally:
            served.close()
        assert blocker.getsockname() == ("127.0.0.1", port)  # still the other program's
    finally:
        blocker.close()


def test_busy_check_without_a_real_room():
    """Cross-platform: a held 127.0.0.1 port is reported, never rebound."""
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    port = blocker.getsockname()[1]
    room = SimpleNamespace(server_address=("192.168.1.5", port), request_queue_size=5)
    try:
        mirrors, notice = portal_loopback.open_mirrors(room, addresses=("127.0.0.1",))
        assert mirrors == []
        assert notice == (f"localhost:{port} is in use by another program; "
                          f"open http://192.168.1.5:{port}/ instead")
    finally:
        blocker.close()


def test_mirrors_never_bind_a_non_loopback_address():
    room = SimpleNamespace(server_address=("192.168.1.5", 0), request_queue_size=5)
    for address in ("0.0.0.0", "::", "192.168.1.5", "8.8.8.8"):
        with pytest.raises(ValueError):
            portal_loopback.open_mirrors(room, addresses=(address,))
    mirrors, _notice = portal_loopback.open_mirrors(room)
    try:
        assert mirrors and all(ipaddress.ip_address(m.server_address[0]).is_loopback for m in mirrors)
    finally:
        for mirror in mirrors:
            mirror.server_close()


def test_loopback_peer_is_the_host_and_loopback_host_names_are_allowed():
    import portal
    server = portal._PortalHTTPServer(("127.0.0.1", 0), PIN, lambda *_: None)
    try:
        server.server_address = ("192.168.1.5", server.server_address[1])  # as if LAN-bound
        port = server.server_address[1]
        assert server.is_host_client("127.0.0.1") and server.is_host_client("::1")
        assert server.is_host_client("192.168.1.5") and not server.is_host_client("192.168.1.9")
        assert not server.is_host_client("127.0.0.2")  # only the mirror's own addresses
        for name in ("localhost", "127.0.0.1", "[::1]"):
            assert server.host_allowed(f"{name}:{port}")
        assert not server.host_allowed(f"evil.example:{port}")
    finally:
        server.server_close()


def _ipv6_loopback_available() -> bool:
    try:
        with socket.socket(socket.AF_INET6) as probe:
            probe.bind(("::1", 0))
        return True
    except OSError:
        return False


def test_a_mirror_serves_the_same_room_sessions_on_every_platform():
    """No 127.0.0.2 needed: a mirror listener hands connections to the room itself."""
    import threading
    owner = headless_owner.HeadlessOwner()
    served = hp.HostedPortal(hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None),
                             ("127.0.0.1", 0), PIN)
    mirror = portal_loopback.LoopbackMirror(("127.0.0.1", 0), served.server)
    thread = threading.Thread(target=mirror.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        room_port, mirror_port = served.port, mirror.server_address[1]

        def via_mirror(method, path, body=None, cookie=""):
            conn = http.client.HTTPConnection("127.0.0.1", mirror_port, timeout=10)
            host = f"localhost:{room_port}"  # what the browser sends for http://localhost:PORT
            conn.request(method, path, json.dumps(body) if body is not None else None,
                         {"Host": host, "Origin": f"http://{host}", "Content-Type": "application/json",
                          **({"Cookie": cookie} if cookie else {})})
            reply = conn.getresponse()
            data = json.loads(reply.read() or b"{}")
            conn.close()
            return reply.status, data, reply.getheader("Set-Cookie", "")

        status, _data, cookie = via_mirror("POST", "/api/login", {"pin": PIN, "name": "Host"})
        assert status == 200
        cookie = cookie.split(";", 1)[0]
        owner.handle("queue.add", {"media": "/m/a.wav"})
        served.publish()
        status, room, _ = _call("127.0.0.1", room_port, "GET", "/api/status", cookie=cookie)
        assert status == 200 and room["state"]["queue_total"] == 1
        status, mirrored, _ = via_mirror("GET", "/api/status", cookie=cookie)
        assert status == 200 and mirrored["state"]["queue_total"] == 1
    finally:
        mirror.shutdown()
        mirror.server_close()
        served.close()


@pytest.mark.skipif(not _ipv6_loopback_available(), reason="IPv6 loopback is switched off here")
def test_ipv6_loopback_reaches_the_room():
    _owner, served = _serve_on("127.0.0.1")
    try:
        assert any(m.server_address[0] == "::1" for m in served.loopback)
        status, _data, _ = _call("::1", served.port, "POST", "/api/login", {"pin": PIN, "name": "Host"},
                                 host_name="[::1]")
        assert status == 200
    finally:
        served.close()


def _serve_on(address):
    owner = headless_owner.HeadlessOwner()
    return owner, hp.HostedPortal(hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None),
                                  (address, 0), PIN)


def test_a_privileged_node_port_degrades_with_its_own_message():
    import errno

    def denied(_address, _room):
        raise PermissionError(errno.EACCES, "denied")

    room = SimpleNamespace(server_address=("192.168.1.5", 666), request_queue_size=5)
    mirrors, notice = portal_loopback.open_mirrors(room, factory=denied)
    assert mirrors == []
    assert notice.startswith("localhost:666 is a privileged port") and "http://192.168.1.5:666/" in notice
