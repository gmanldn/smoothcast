"""TV apps: finding the room by asking the network. Loopback only; the real port is never opened here."""
import json
import socket
from types import SimpleNamespace

import pytest

import tv_apps_discovery


class Room:
    def __init__(self, **kw):
        listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        listener.bind(("127.0.0.1", 0))
        self.address = listener.getsockname()
        self.clock = [0.0]
        service = SimpleNamespace(server=SimpleNamespace(server_address=("127.0.0.1", 8096)), server_id="a" * 32,
                                  room_name=lambda: "Møller house")
        self.found = tv_apps_discovery.Discovery(listener, lambda peer: tv_apps_discovery.describe(service, peer),
                                                 clock=lambda: self.clock[0], **kw)
        self.app = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.app.settimeout(10)

    def ask(self, *questions):
        for question in questions:
            self.app.sendto(question, self.address)

    def close(self):
        self.found.close()
        self.app.close()


@pytest.fixture
def room():
    made = Room(allowed=lambda address: address == "127.0.0.1")
    yield made
    made.close()


def test_an_app_that_asks_learns_the_rooms_address_and_noise_gets_nothing(room):
    room.ask(b"hello", b"", b"\xff" * 200, b"who is EmbyServer?", b"Who is JellyfinServer?")
    assert json.loads(room.app.recv(2048)) == {
        "Address": "http://127.0.0.1:8096", "Id": "a" * 32, "Name": "Møller house", "EndpointAddress": None}
    room.ask(b"who is jellyfinserver?\0")
    assert json.loads(room.app.recv(2048))["Id"] == "a" * 32


def test_answers_are_few_so_nobody_can_be_flooded(room):
    room.ask(*[b"who is JellyfinServer?"] * 30)
    for _ in range(tv_apps_discovery.MOST_EACH):
        room.app.recv(2048)
    room.app.settimeout(0.3)
    with pytest.raises(TimeoutError):
        room.app.recv(2048)
    room.app.settimeout(10)
    room.clock[0] = tv_apps_discovery.WINDOW + 1
    room.ask(b"who is JellyfinServer?")
    assert room.app.recv(2048)


def test_only_the_home_network_is_answered():
    room = Room()                                           # the real rule, which leaves loopback out too
    try:
        room.ask(b"who is JellyfinServer?")
        room.app.settimeout(0.3)
        with pytest.raises(TimeoutError):
            room.app.recv(2048)
        assert [room.found._may_answer(a) for a in ("192.168.1.9", "10.1.2.3", "8.8.8.8", "169.254.1.1", "x")] == [
            True, True, False, False, False]
    finally:
        room.close()


@pytest.mark.parametrize(("host", "context"), [("127.0.0.1", ""), ("8.8.8.8", ""), ("192.168.1.9", "1")])
def test_a_room_with_nobody_to_tell_and_a_test_never_listen(monkeypatch, host, context):
    monkeypatch.setenv("SMOOTHCAST_TEST_CONTEXT", context)
    monkeypatch.setattr(tv_apps_discovery.socket, "socket", lambda *_a: pytest.fail("opened a socket"))
    assert tv_apps_discovery.start(SimpleNamespace(server=SimpleNamespace(server_address=(host, 8096)))) is None


@pytest.mark.parametrize(("bound", "peer", "told"), [
    ("192.168.1.20", "192.168.1.7", "http://192.168.1.20:8097"),
    ("192.168.1.20", "127.0.0.1", "http://192.168.1.20:8097"),
    ("127.0.0.1", "127.0.0.1", None),
    ("203.0.113.9", "192.168.1.7", None),
])
def test_the_address_to_type_is_one_a_tv_can_reach(bound, peer, told):
    service = SimpleNamespace(server=SimpleNamespace(server_address=(bound, 8097)), server_id="x",
                              room_name=lambda: "Den")
    assert tv_apps_discovery.address_to_type(service, peer) == told


def test_a_room_listening_everywhere_names_the_way_to_the_network(monkeypatch):
    asked = []

    class Route:
        def __init__(self, *_kind): pass
        def __enter__(self): return self
        def __exit__(self, *_exc): pass
        def connect(self, where): asked.append(where[0])
        def getsockname(self): return ("192.168.1.20", 1)

    monkeypatch.setattr(tv_apps_discovery.socket, "socket", Route)
    service = SimpleNamespace(server=SimpleNamespace(server_address=("0.0.0.0", 8096)), server_id="x",
                              room_name=lambda: "Den")
    assert tv_apps_discovery.address_to_type(service, "192.168.1.7") == "http://192.168.1.20:8096"
    assert tv_apps_discovery.address_to_type(service, "127.0.0.1") == "http://192.168.1.20:8096"
    assert asked == ["192.168.1.7", "192.0.2.1"], "the host's own page asks for the way out, not for itself"
    monkeypatch.setattr(Route, "connect", lambda *_a: (_ for _ in ()).throw(OSError("unreachable")))
    assert tv_apps_discovery.address_to_type(service, "127.0.0.1") is None
