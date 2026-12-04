"""A SIGTERM'd daemon says goodbye to the house mesh before it exits (#3523).

The daemon is a real child process (``sc_core_daemon.main``) in an isolated HOME. Its
mesh and a peer ``MeshService`` in this process talk only over loopback (127.0.0.1 and
127.0.0.2), on a private beacon port, multicast off, seeds pointing at each other; the
house name claim is a stand-in. The peer must record the daemon's departure as a
``goodbye`` (not a missed-heartbeat timeout) shortly after the signal.
"""
from __future__ import annotations

import http.client
import json
import signal
import socket
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import headless_e2e as e2e  # noqa: E402
from daemon_isolation import guarded  # noqa: E402
import mesh_service  # noqa: E402

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux loopback aliases")]

PEER_IP = "127.0.0.2"

DRIVER = textwrap.dedent('''
    import os, sys
    sys.path[:0] = [{src!r}]
    port, peer = int(sys.argv[1]), sys.argv[2]
    import entry_name, headless_mesh, mesh_service

    class NoEntry:  # no zeroconf from a test
        def __init__(self, *a, **k): pass
        def apply(self, primary): pass
        def close(self): pass

    entry_name.EntryName = NoEntry
    # Loopback stands in for the LAN here only; the real LAN is never a mesh address,
    # so the core tick cannot move this mesh onto it.
    headless_mesh.mesh_address = lambda ip: ip if ip.startswith("127.") else None
    real_config, real_settings = mesh_service.MeshConfig, mesh_service.load_settings

    def config(*a, **k):
        k.update(beacon_port=port, multicast=False, seeds=(peer,))
        return real_config(*a, **k)

    mesh_service.MeshConfig = config
    mesh_service.load_settings = lambda path=None: {{**real_settings(path),
        "remote_acquisition": False, "accept_acquisition": False}}
    import sc_core_daemon
    print("DAEMON_PID", os.getpid(), flush=True)
    raise SystemExit(sc_core_daemon.main())
''').format(src=str(ROOT / "src"))


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def daemon_mesh_nodes(port: int) -> set[str]:
    """Node ids in the daemon room's ``/api/mesh`` view, via a host login (empty while starting)."""
    def call(method, path, body=None, cookie=""):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        head = {"Host": f"127.0.0.1:{port}", "Origin": f"http://127.0.0.1:{port}",
                "Content-Type": "application/json", **({"Cookie": cookie} if cookie else {})}
        conn.request(method, path, json.dumps(body) if body is not None else None, head)
        reply = conn.getresponse()
        return reply.status, json.loads(reply.read() or b"{}"), reply.getheader("Set-Cookie", "")
    try:
        status, _, cookie = call("POST", "/api/login", {"pin": e2e.PIN, "name": "Host"})
        if status != 200:
            return set()
        status, data, _ = call("GET", "/api/mesh", cookie=cookie.split(";", 1)[0])
    except OSError:
        return set()
    nodes = data.get("mesh", {}).get("nodes", []) if status == 200 else []
    return {n.get("node_id") or n.get("id") for n in nodes if isinstance(n, dict)}


def wait_for(predicate, what, timeout):
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        assert time.monotonic() < deadline, what
        time.sleep(0.05)


def test_sigterm_sends_the_mesh_goodbye_the_peer_records_it(tmp_path):
    try:
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM).bind((PEER_IP, 0))
    except OSError:
        pytest.skip("no 127.0.0.2 loopback alias here")
    port = free_udp_port()
    peer = mesh_service.MeshService(mesh_service.MeshConfig(
        bind_ip=PEER_IP, name="peer", beacon_port=port, multicast=False, seeds=("127.0.0.1",),
        state_dir=tmp_path, cache_path=tmp_path / "mesh-cache.json"))
    box = guarded(e2e.Sandbox(), mesh=True)
    proc = None
    try:
        assert peer.start()
        env = {**box.env(), "SMOOTHCAST_PORTAL_BIND": "127.0.0.1",
               "SMOOTHCAST_PORTAL_PORT": str(box.portal_port), "SMOOTHCAST_PIN": e2e.PIN}
        proc = subprocess.Popen([sys.executable, "-c", DRIVER, str(port), PEER_IP], cwd=box.root,
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        members = wait_for(lambda: [m for m in peer.membership.members() if m.node_id != peer.node_id],
                           "the daemon's mesh joined the peer", timeout=60)
        daemon_id = members[0].node_id
        # Both sides must know each other: the goodbye goes to the peers the daemon has heard.
        wait_for(lambda: peer.node_id in daemon_mesh_nodes(box.portal_port),
                 "the daemon's mesh knows the peer", timeout=60)
        signalled = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=30) == 0
        tomb = wait_for(lambda: peer.membership.tombstone(daemon_id), "the peer saw the daemon leave",
                        timeout=5)
        assert tomb.reason == "goodbye", tomb
        assert time.monotonic() - signalled < 15
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
        out = proc.stdout.read() if proc is not None and proc.stdout else ""
        peer.stop(graceful=False)
        box.close()
        print(out[-4000:])
