"""When the mesh leader crashes, no computer loses or reorders its Up Next (#1244).

Real daemons on loopback behind the fault proxy. The leader only answers for the shared room
address; every computer owns its own queue, and keeps it while the leader changes.
"""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import local_api_transport
import mesh_cluster

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux loopback aliases")]


def _ask(node, op: str, params: dict | None = None) -> dict:
    reply = local_api_transport.request(node.sandbox.socket_path, op, params or {})
    assert reply["ok"], reply
    return reply["result"]


def _queue(node) -> list[str]:
    return [Path(row["item"]).name for row in _ask(node, "status")["room"]["queue"]["items"]]


def _leader(cluster, nodes) -> str | None:
    """The one leader all *nodes* name, or None while they differ."""
    named = {cluster.status(index).get("primary") for index in nodes}
    return named.pop() if len(named) == 1 else None


def test_every_queue_survives_the_crash_and_return_of_the_leader():
    with mesh_cluster.Cluster(3) as cluster:
        cluster.wait_listed(3)
        ids = [cluster.status(index)["local"] for index in range(3)]
        first = mesh_cluster.wait_for(lambda: _leader(cluster, range(3)), "the three never agreed on a leader", 20)
        wanted = {}
        for node in cluster.nodes:
            wanted[node.index] = [f"{node.name}-{part}.wav" for part in ("third", "first", "second")]
            for name in wanted[node.index]:
                path = mesh_cluster.e2e.tiny_wav(node.sandbox.media / name, 1.0)
                assert _ask(node, "queue.add", {"media": str(path)})["accepted"] is True
            assert _queue(node) == wanted[node.index]

        lost = ids.index(first)
        rest = [index for index in range(3) if index != lost]
        cluster.kill(lost)
        second = mesh_cluster.wait_for(lambda: (new := _leader(cluster, rest)) != first and new,
                                       "the others never chose a new leader", 30)
        assert second in {ids[index] for index in rest}
        for index in rest:
            assert _queue(cluster.nodes[index]) == wanted[index]

        cluster.start(lost)
        cluster.wait_listed(3, timeout=20)
        mesh_cluster.wait_for(lambda: _leader(cluster, range(3)), "the three never agreed again", 30)
        for node in cluster.nodes:
            assert _queue(node) == wanted[node.index], node.log()
