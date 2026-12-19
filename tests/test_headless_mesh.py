"""The daemon-hosted room runs the house mesh through the desktop's cast_mesh hook (#3477).

Loopback fakes only: ``MeshService`` and ``EntryName`` are stand-ins, so no UDP beacon,
zeroconf or LAN traffic happens; everything else is the real served room.
"""
import http.client
import json
import time
from types import SimpleNamespace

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

    discovered = 0

    def discovery_changed(self):
        self.discovered += 1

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


# -- #3523: core ensure_mesh, LAN address changes, discovery feed -----------------------

class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Calls:
    """cast_mesh stand-ins: record starts/stops/recoveries and keep a service per start."""

    def __init__(self, monkeypatch, healthy=True):
        import cast_mesh
        self.starts, self.stops, self.recoveries = [], 0, 0
        self.healthy = healthy

        def start(window, address):
            self.starts.append((address, window._portal.port))
            window._mesh = SimpleNamespace(state="running", request_recovery=lambda cb: None)

        def stop(window, graceful=None):
            self.stops += 1
            window._mesh = None

        def recover(window, service):
            self.recoveries += 1
            return False

        monkeypatch.setattr(cast_mesh, "start", start)
        monkeypatch.setattr(cast_mesh, "stop", stop)
        monkeypatch.setattr(cast_mesh, "recover", recover)
        monkeypatch.setattr(cast_mesh, "push_clients", lambda window, **k: None)


def daemon_mesh(bind_ip, clock, **kw):
    server = SimpleNamespace(uploads=SimpleNamespace(root="/tmp"), room=None)
    host = SimpleNamespace(cfg={}, _closing=False)
    return headless_mesh.DaemonMesh(host, server, name="smoothcast-test", port=4321,
                                    bind_ip=bind_ip, clock=clock, interval=60.0, **kw)


def test_a_healthy_mesh_on_a_steady_address_is_only_asked_to_recover(monkeypatch):
    calls, clock = Calls(monkeypatch), Clock()
    mesh = daemon_mesh("192.168.1.5", clock)
    assert mesh.start() and calls.starts == [("192.168.1.5", 4321)]
    for _ in range(100):
        clock.now += 3.0
        mesh.ensure("192.168.1.5")
    assert len(calls.starts) == 1 and calls.recoveries == 100 and mesh.restarts == 0
    mesh.close()
    assert calls.stops == 1


def test_a_flapping_address_never_restarts_the_mesh(monkeypatch):
    calls, clock = Calls(monkeypatch), Clock()
    mesh = daemon_mesh("192.168.1.5", clock)
    mesh.start()
    for i in range(200):                       # 10 minutes of a link flipping every 3 s
        clock.now += 3.0
        mesh.ensure("10.0.0.7" if i % 2 else "192.168.1.5")
    assert len(calls.starts) == 1 and mesh.restarts == 0
    mesh.close()


def test_a_stable_new_address_restarts_once_without_advertising_a_dead_room_port(monkeypatch):
    calls, clock = Calls(monkeypatch), Clock()
    mesh = daemon_mesh("192.168.1.5", clock)
    mesh.start()
    clock.now += 120.0
    for _ in range(40):
        clock.now += 3.0
        mesh.ensure("10.0.0.7")
    # The room still listens on 192.168.1.5 (the bind is fixed): no room port for peers.
    assert calls.starts == [("192.168.1.5", 4321), ("10.0.0.7", None)] and mesh.restarts == 1
    for _ in range(40):                        # back home: one more restart, port advertised again
        clock.now += 3.0
        mesh.ensure("192.168.1.5")
    assert calls.starts[-1] == ("192.168.1.5", 4321) and mesh.restarts == 2
    mesh.close()


def test_restarts_are_at_most_one_a_minute_even_when_the_address_keeps_moving(monkeypatch):
    calls, clock = Calls(monkeypatch), Clock()
    mesh = daemon_mesh("192.168.1.5", clock)
    mesh.start()
    for step in range(200):                    # ten minutes; a new address every 21 s
        clock.now += 3.0
        mesh.ensure(f"10.0.0.{step // 7 + 1}")
    assert 1 <= mesh.restarts <= 10 and len(calls.starts) == mesh.restarts + 1


def test_loopback_room_starts_the_mesh_once_a_lan_address_is_stable(monkeypatch):
    calls, clock = Calls(monkeypatch), Clock()
    mesh = daemon_mesh("127.0.0.1", clock)
    assert mesh.start() is False and calls.starts == []
    for _ in range(3):
        clock.now += 3.0
        mesh.ensure("127.0.0.1")               # never a loopback mesh
        mesh.ensure(None)
    assert calls.starts == []
    for _ in range(5):
        clock.now += 3.0
        mesh.ensure("192.168.1.9")
    assert calls.starts == [("192.168.1.9", None)]
    mesh.close()
    assert calls.stops == 1


def test_an_off_or_failed_mesh_is_asked_again_at_most_once_a_minute(monkeypatch):
    calls, clock = Calls(monkeypatch), Clock()
    import cast_mesh
    monkeypatch.setattr(cast_mesh, "start", lambda window, address: calls.starts.append(address))
    mesh = daemon_mesh("192.168.1.5", clock)
    mesh.start()                               # mesh_enabled false: cast_mesh leaves _mesh unset
    for _ in range(100):                       # five minutes of core ticks
        clock.now += 3.0
        mesh.ensure("192.168.1.5")
    assert 5 <= len(calls.starts) <= 6


def test_close_wins_over_a_late_core_tick(monkeypatch):
    calls, clock = Calls(monkeypatch), Clock()
    mesh = daemon_mesh("192.168.1.5", clock)
    mesh.start()
    mesh.close()
    clock.now += 600.0
    mesh.ensure("10.0.0.7")
    mesh.ensure("10.0.0.7")
    assert len(calls.starts) == 1


def test_core_ports_keep_the_hosted_rooms_mesh_alive():
    import threading
    import sc_core_steps
    seen = []
    room = SimpleNamespace(mesh=SimpleNamespace(ensure=seen.append, service=None))
    hosted = []
    ports = sc_core_steps.make_ports(threading.Event(), hosted)
    ports.ensure_mesh("192.168.1.5")           # before the room is up: nothing to do
    hosted.append(room)
    ports.ensure_mesh("192.168.1.5")
    assert seen == ["192.168.1.5"] and ports.mesh_summary()["state"] == "off"
    assert sc_core_steps.make_ports(threading.Event()).mesh_summary() == {}


def test_served_room_feeds_the_daemons_discovered_receivers_to_the_mesh(fakes):
    """The desktop hands its Cast/DLNA scan to the mesh; the daemon does it from *discovered*."""
    fakes.setattr(mesh_service, "load_settings", lambda path=None: settings())
    fakes.setattr(headless_mesh, "mesh_address", lambda ip: ip)
    fakes.setattr(headless_mesh, "PUSH_SECONDS", 0.05)
    tv = SimpleNamespace(uuid="abc-123", name="Living room TV", host="192.168.1.40", port=8009)
    speaker = SimpleNamespace(location="http://192.168.1.41:1400/desc.xml", name="Kitchen")
    found = {"lists": ([tv], [])}
    # Inject the directory's snapshot, not the mesh constructor: this test
    # must catch missing production wiring between the two components.
    import headless_discovery
    fakes.setattr(headless_discovery.ReceiverDirectory, "discovered", lambda self: found["lists"])
    served, call, cookie = serve()
    try:
        wait_for(lambda: served.server.mesh_feed is not None, "mesh feed attached")
        service = FakeService.made[-1]
        wait_for(lambda: service.discovered >= 1, "the scan reached the mesh")
        ids = {d.id for d in served.host._mesh_discovery.snapshot()}
        assert ids == {"cast-abc-123"}
        found["lists"] = ([tv], [speaker])
        wait_for(lambda: service.discovered >= 2, "a changed scan reached the mesh")
        assert len(served.host._mesh_discovery.snapshot()) == 2
        count = service.discovered
        time.sleep(0.3)                        # unchanged scans are not re-sent
        assert service.discovered == count
    finally:
        served.close()


def test_house_library_observes_the_rooms_peers_like_the_desktop_activity_timer(fakes):
    """Desktop: ``mesh.observe_peers(view.peers)`` each activity tick; daemon: RoomPresence peers."""
    import room_presence
    fakes.setattr(mesh_service, "load_settings", lambda path=None: settings())
    fakes.setattr(headless_mesh, "mesh_address", lambda ip: ip)
    fakes.setattr(headless_mesh, "PUSH_SECONDS", 0.05)
    peers = [{"id": "peer-1", "name": "Den PC", "compatible": True}]

    def start(self):
        self.peers = SimpleNamespace(snapshot=lambda: list(peers), close=lambda: None)
    fakes.setattr(room_presence.RoomPresence, "start", start)
    served, call, cookie = serve()
    seen = []
    served.host._mesh_library = SimpleNamespace(observe_peers=seen.append)
    try:
        wait_for(lambda: len(seen) >= 2, "the library saw the room's peers")
        assert seen[0] == peers
    finally:
        served.close()
