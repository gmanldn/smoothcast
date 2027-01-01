"""The one-library budget (#9317): 30 s from indexed to listed, and no duplicate computer."""
from __future__ import annotations

import hashlib
import socket
from types import SimpleNamespace

import pytest

import mesh_library
import paths
import peer_discovery
import replica_manager
import replica_store
import room_presence

LISTED_WITHIN_S = 30.0


@pytest.fixture
def world(tmp_path):
    now = [1000.0]
    store = replica_store.ReplicaStore(tmp_path / "replicas.sqlite3", clock=lambda: now[0])
    yield now, store
    store.close()


def library(tmp_path, store, now, generation):
    asked: list[float] = []

    class Fetcher:
        def set_peers(self, peers):
            pass

        def url_of(self, origin):
            return None

        def __call__(self, origin, path, params):
            asked.append(now[0])
            return 200, dict(generation)

    indexer = SimpleNamespace(resolve_path=lambda key: None)
    mesh = mesh_library.MeshLibrary(indexer, store=store, fetcher=Fetcher(), clock=lambda: now[0])
    return mesh, asked


def test_a_change_is_noticed_early_enough_for_the_next_tick(tmp_path, world):
    now, store = world
    mesh, asked = library(tmp_path, store, now, {"epoch": "e", "seq": 1})
    for _ in range(31):                         # the daemon observes peers every second
        mesh.observe_peers([{"id": "a", "name": "study"}])
        now[0] += 1
    gaps = [b - a for a, b in zip(asked, asked[1:])]
    tick = 10.0                                 # ReplicaManager.start's interval
    assert gaps and max(gaps) + tick < LISTED_WITHIN_S, gaps


@pytest.mark.parametrize("failure", [OSError("refused"), (429, {"error": "busy"}),
                                     (404, {"error": "Library sharing is not enabled"}), (503, {})])  # still starting
def test_a_peer_that_answers_again_is_synced_without_waiting_out_the_backoff(world, failure):
    now, store = world

    def fetch(origin, path, params):
        if isinstance(failure, BaseException):
            raise failure
        return failure

    manager = replica_manager.ReplicaManager(store, fetch, clock=lambda: now[0])
    manager.on_peer_seen("a", "study", {"epoch": "e", "seq": 1})
    assert not manager.sync("a")
    manager.on_peer_seen("a", "study")          # presence alone proves nothing
    assert store.origin("a")["backoff_until"] > now[0]
    manager.on_peer_seen("a", "study", {"epoch": "e", "seq": 1})
    assert store.origin("a")["backoff_until"] <= now[0]


def test_a_restart_does_not_wait_out_a_backoff_left_by_a_dropped_link(world):
    now, store = world

    def refuse(origin, path, params):
        raise OSError("refused")

    before = replica_manager.ReplicaManager(store, refuse, clock=lambda: now[0])
    before.on_peer_seen("a", "study", {"epoch": "e", "seq": 1})
    assert not before.sync("a")
    after = replica_manager.ReplicaManager(
        store, lambda *_: (200, {"epoch": "e", "at_seq": 1, "entries": [], "next": None, "changes": [],
                                 "to": 1, "more": False}), clock=lambda: now[0])
    assert after.tick() == [], "nobody has answered yet"
    after.on_peer_seen("a", "study", {"epoch": "e", "seq": 1})
    assert after.tick() == ["a"]


def test_bad_data_keeps_its_backoff_however_often_the_peer_answers(world):
    now, store = world
    manager = replica_manager.ReplicaManager(store, lambda *a: (200, {"nonsense": True}),
                                             clock=lambda: now[0])
    manager.on_peer_seen("a", "study", {"epoch": "e", "seq": 1})
    assert not manager.sync("a")
    manager.on_peer_seen("a", "study", {"epoch": "e", "seq": 1})
    assert store.origin("a")["backoff_until"] == now[0] + 60


def test_a_restarted_room_announces_the_same_instance(monkeypatch):
    seen = []
    monkeypatch.setattr(peer_discovery, "PeerDirectory",
                        lambda *a, **k: seen.append(k["instance_id"]))
    for _start in range(2):
        room_presence._peer_directory("192.168.1.5", "smoothcast-study", 8000, zeroconf=None)
    assert seen[0] == seen[1] and len(seen[0]) == 32
    monkeypatch.setattr(peer_discovery.uuid, "getnode", lambda: 2)
    room_presence._peer_directory("192.168.1.5", "smoothcast-study", 8000, zeroconf=None)
    assert seen[2] != seen[0], "another computer with a copied config must differ"


def test_a_restart_keeps_the_instance_when_python_finds_no_hardware_address(monkeypatch, tmp_path):
    """Python then invents a new number per process, and every restart looked like one more computer."""
    def card(name, kind, index, address):
        (tmp_path / name).mkdir()
        for fact, value in (("addr_assign_type", kind), ("ifindex", index), ("address", address)):
            (tmp_path / name / fact).write_text(f"{value}\n", encoding="ascii")

    invented = iter((0x0123456789AB, 0x0F23456789AB, 0x0923456789AB))
    monkeypatch.setattr(peer_discovery.uuid, "getnode", lambda: next(invented))
    monkeypatch.setattr(peer_discovery, "_NETWORK_CARDS", tmp_path)
    card("lo", 0, 1, "00:00:00:00:00:00")
    card("tun0", 0, 2, "")
    card("veth9", 1, 3, "de:9b:c7:4f:1a:23")
    card("eth0", 0, 4, "02:fc:00:00:00:01")
    first, restarted = (peer_discovery.stable_instance_id() for _start in range(2))
    assert first == restarted
    (tmp_path / "eth0" / "address").write_text("02:fc:00:00:00:02\n", encoding="ascii")
    assert peer_discovery.stable_instance_id() != first, "another computer must differ"


def test_a_computer_whose_address_python_finds_keeps_the_instance_it_always_had(monkeypatch):
    monkeypatch.setattr(peer_discovery.uuid, "getnode", lambda: 0x02FC00000001)
    seed = f"{0x02FC00000001}|{socket.gethostname()}|{paths.config_dir()}"
    assert peer_discovery.stable_instance_id() == hashlib.sha256(seed.encode()).hexdigest()[:32]
