"""What the cluster harness does while a daemon's mesh is still starting (#10344). No daemon runs."""
from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mesh_cluster

STARTING = (503, {"ok": False, "error": "The mesh is not running"}, {})
BOTH = (200, {"ok": True, "mesh": {"nodes": [{"node_id": "a"}, {"node_id": "b"}]}}, {})


def cluster(*answers) -> tuple[mesh_cluster.Cluster, list]:
    """A cluster of one stand-in node that gives these answers, the last one for ever."""
    asked: list = []

    def request(method, path):
        asked.append((method, path))
        return answers[min(len(asked), len(answers)) - 1]

    made = object.__new__(mesh_cluster.Cluster)
    made.nodes = [SimpleNamespace(client=SimpleNamespace(request=request), log=lambda: "the log")]
    return made, asked


def test_a_mesh_that_is_still_starting_is_waited_for():
    made, asked = cluster(STARTING, STARTING, BOTH)
    made.wait_listed(2, timeout=5)
    assert asked == [("GET", "/api/mesh")] * 3


def test_a_mesh_that_never_starts_still_fails_at_the_limit():
    made, asked = cluster(STARTING)
    with pytest.raises(AssertionError, match="node 0: its mesh never started: the log"):
        made.wait_listed(2, timeout=0.3)
    assert len(asked) > 1


def test_too_few_nodes_after_the_start_is_not_blamed_on_the_start():
    made, _asked = cluster(STARTING, BOTH)
    with pytest.raises(AssertionError, match="node 0 never listed 3 nodes"):
        made.wait_listed(3, timeout=0.3)


@pytest.mark.parametrize("answer", [
    (500, {"ok": False, "error": "The mesh is not running"}, {}),
    (503, {"ok": False, "error": "The room is closing"}, {}),
    (401, {"ok": False, "error": "Join the room first"}, {}),
])
def test_any_other_refusal_still_fails_at_once(answer):
    made, asked = cluster(STARTING, answer, BOTH)
    with pytest.raises(AssertionError, match=f"/api/mesh returned {answer[0]}"):
        made.wait_listed(2, timeout=5)
    assert len(asked) == 2


def test_only_waiting_is_forgiving():
    made, _asked = cluster(STARTING)
    with pytest.raises(AssertionError, match="/api/mesh returned 503"):
        made.peers(0)
