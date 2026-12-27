"""The loopback cluster harness: real daemons find each other and nothing survives (#9316)."""
from __future__ import annotations

from pathlib import Path
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mesh_cluster  # noqa: E402

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux loopback aliases")]


def test_two_daemons_list_each_other_and_stop():
    started = time.monotonic()
    with mesh_cluster.Cluster(2) as cluster:
        cluster.wait_listed(2)
        assert cluster.peers(0) == cluster.peers(1)
        assert all(cluster.proxy.forwarded.values()), "the nodes bypassed the proxy"
        roots = [node.sandbox.root for node in cluster.nodes]
    assert not any(root.exists() for root in roots)
    assert time.monotonic() - started < 20


def test_a_partition_hides_the_peer_until_healed_and_a_failure_leaves_nothing():
    with pytest.raises(RuntimeError, match="midway"):
        with mesh_cluster.Cluster(2) as cluster:
            cluster.wait_listed(2)
            cluster.proxy.partition(0, 1)
            cluster.wait_listed(1, timeout=20)
            cluster.proxy.heal()
            cluster.wait_listed(2, timeout=20)
            roots = [node.sandbox.root for node in cluster.nodes]
            raise RuntimeError("midway")
    assert not any(mesh_cluster.e2e.live_processes(root) for root in roots)
