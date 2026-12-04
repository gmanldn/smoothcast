"""The daemon-hosted room runs the house mesh through the desktop's cast_mesh hook (#3477).

Loopback fakes only: ``MeshService`` and ``EntryName`` are stand-ins, so no UDP beacon,
zeroconf or LAN traffic happens; everything else is the real served room.
"""
import http.client
import json
import time

import pytest

import entry_name
import headless_mesh
import headless_owner
import headless_portal as hp
import mesh_service


class FakeFeed:
    def snapshot(self):
        return {"nodes": [{"id": "n1"}], "local_id": "n1"}, 7

    def close_keys(self, keys):
        pass


class FakeService:
    made: list = []

    def __init__(self, config):
        self.config = config
        self.node_id = "n1"
        self.state = "new"
        self.primary_listeners = []
        self.feed = FakeFeed()
        self.clients = []
        self.stopped = []
        FakeService.made.append(self)

    def start(self):
        self.state = "running"
        return True

    def healthy(self):
        return self.state == "running"

    def heartbeat_snapshot(self):
        return None

    def acquisition_activity(self):
        return []

    def set_clients(self, people, screens):
        self.clients.append([p.get("name") for p in people])

    def discovery_changed(self):
        pass

    def retire(self):
        self.state = "stopping"

    def stop(self, graceful=True):
        self.stopped.append(graceful)


class FakeEntry:
    def __init__(self, bind_ip, port, **_):
        self.closed = False

    def apply(self, primary):
        pass

    def close(self):
        self.closed = True


def settings(enabled=True):
    return {"enabled": enabled, "strict": False, "seeds": [],
            "remote_acquisition": False, "accept_acquisition": False}


@pytest.fixture
def fakes(monkeypatch):
    FakeService.made = []
    monkeypatch.setattr(mesh_service, "MeshService", FakeService)
    monkeypatch.setattr(entry_name, "EntryName", FakeEntry)
    return monkeypatch


def wait_for(predicate, what, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, what
        time.sleep(0.02)


def serve():
    owner = headless_owner.HeadlessOwner()
    served = hp.HostedPortal(hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None),
                             ("127.0.0.1", 0), "246810")

    def call(method, path, body=None, cookie=""):
        conn = http.client.HTTPConnection("127.0.0.1", served.port, timeout=10)
        head = {"Host": f"127.0.0.1:{served.port}", "Origin": f"http://127.0.0.1:{served.port}",
                "Content-Type": "application/json", **({"Cookie": cookie} if cookie else {})}
        conn.request(method, path, json.dumps(body) if body is not None else None, head)
        reply = conn.getresponse()
        return reply.status, json.loads(reply.read() or b"{}"), reply.getheader("Set-Cookie", "")

    status, _, cookie = call("POST", "/api/login", {"pin": "246810", "name": "Host"})
    assert status == 200
    return served, call, cookie.split(";", 1)[0]


def test_only_a_private_non_loopback_address_runs_the_mesh():
    assert headless_mesh.mesh_address("192.168.1.5") == "192.168.1.5"
    assert headless_mesh.mesh_address("10.0.0.2") == "10.0.0.2"
    for ip in ("127.0.0.1", "8.8.8.8", "", "not-an-ip", "::1"):
        assert headless_mesh.mesh_address(ip) is None, ip


def test_served_room_answers_api_mesh_while_running_and_stops_it_with_the_room(fakes):
    fakes.setattr(mesh_service, "load_settings", lambda path=None: settings())
    fakes.setattr(headless_mesh, "mesh_address", lambda ip: ip)   # loopback stands in for the LAN
    served, call, cookie = serve()
    try:
        wait_for(lambda: served.server.mesh_feed is not None, "mesh feed attached")
        status, data, _ = call("GET", "/api/mesh", cookie=cookie)
        assert status == 200 and data["mesh"]["nodes"] == [{"id": "n1"}] and data["event"] == 7
        service = FakeService.made[-1]
        assert service.config.bind_ip == "127.0.0.1" and service.config.room_port == served.port
        assert service.config.name.startswith("smoothcast")
        # The room's people reach the mesh, as the desktop's 1 s timer pushes them.
        wait_for(lambda: ["Host"] in service.clients, "roster pushed to the mesh")
    finally:
        served.close()
    assert served.server.mesh_feed is None and served.host._mesh is None
    wait_for(lambda: service.stopped, "mesh stopped with the room")
    assert len(FakeService.made) == 1


def test_mesh_disabled_in_config_starts_nothing_and_api_mesh_stays_honest(fakes):
    fakes.setattr(mesh_service, "load_settings", lambda path=None: settings(enabled=False))
    fakes.setattr(headless_mesh, "mesh_address", lambda ip: ip)
    served, call, cookie = serve()
    try:
        time.sleep(0.2)
        assert FakeService.made == []
        status, data, _ = call("GET", "/api/mesh", cookie=cookie)
        assert status == 503 and "not running" in data.get("error", "")
    finally:
        served.close()


def test_loopback_only_room_never_constructs_a_mesh(fakes):
    def never(path=None):
        raise AssertionError("a loopback-only room must not even read mesh settings")
    fakes.setattr(mesh_service, "load_settings", never)
    served, call, cookie = serve()
    try:
        assert served.mesh.address is None
        assert call("GET", "/api/mesh", cookie=cookie)[0] == 503
    finally:
        served.close()
    assert FakeService.made == []


def test_an_existing_house_name_is_reused_not_claimed_twice(fakes):
    fakes.setattr(mesh_service, "load_settings", lambda path=None: settings())
    fakes.setattr(headless_mesh, "mesh_address", lambda ip: ip)
    import room_presence
    shared = FakeEntry("127.0.0.1", 0)
    # The room's presence hook claims the house name (on a LAN bind); the mesh must reuse it.
    fakes.setattr(room_presence.RoomPresence, "start", lambda self: setattr(self, "entry", shared))
    owner = headless_owner.HeadlessOwner()
    host = hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None)
    served = hp.HostedPortal(host, ("127.0.0.1", 0), "246810")
    try:
        wait_for(lambda: served.server.mesh_feed is not None, "mesh feed attached")
        assert host._entry_name is shared and host._mesh_entry_owned is False
        mesh_closed_first = []
        fakes.setattr(shared, "close", lambda: mesh_closed_first.append(served.host._mesh is None))
    finally:
        served.close()
    assert mesh_closed_first == [True]      # presence closes the name, after the mesh let go of it
