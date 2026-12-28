"""The loopback cluster harness: real daemons find each other and nothing survives (#9316)."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mesh_cluster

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


# 240.0.0.1 is reserved: without the guard the kernel itself refuses it, so nothing is ever sent.
_REACH_OUT = """
import socket
for kind, call in ((socket.SOCK_DGRAM, lambda s: s.sendto(b"x", ("240.0.0.1", 9))),
                   (socket.SOCK_STREAM, lambda s: s.connect(("240.0.0.1", 8009)))):
    with socket.socket(socket.AF_INET, kind) as sock:
        try:
            call(sock)
            print("sent")
        except PermissionError as refused:
            print(refused)
        except OSError as other:
            print("not guarded:", other)
"""


def test_a_node_that_reaches_past_loopback_is_refused_and_fails_the_cluster():
    """The harness never uses an address outside this machine (#9316)."""
    with pytest.raises(AssertionError, match="reached for the LAN"):
        with mesh_cluster.Cluster(2) as cluster:
            node = cluster.nodes[0]
            root = node.sandbox.root
            # A child in the daemon's own environment, as its helpers are started.
            said = subprocess.run([sys.executable, "-c", _REACH_OUT], cwd=root, text=True, timeout=30,
                                  env=node.sandbox.service_env(node.receiver.port),
                                  capture_output=True, check=True).stdout.splitlines()
            assert len(said) == 2 and all("loopback only" in line for line in said), said
    assert not root.exists() and not mesh_cluster.e2e.live_processes(root)
