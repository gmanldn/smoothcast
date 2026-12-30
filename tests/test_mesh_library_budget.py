"""The one-library budget (#9317): 30 s from indexed to listed, and no duplicate computer."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import mesh_library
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
