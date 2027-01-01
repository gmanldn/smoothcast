"""Two to five real SmoothCast daemons on loopback, meshed through a fault proxy (#9316).

Each node is ``sc_core_daemon.main`` in its own ``headless_e2e.Sandbox`` (private
HOME, state, cache, ports, fake receiver), started as ``test_headless_mesh_goodbye``
starts one: loopback stands in for the LAN, multicast is off, the beacon port is
private and the seeds are the proxy's aliases. ``daemon_isolation.guarded``
refuses, and fails the test on, any socket that leaves loopback.

Room presence runs as shipped over ``mesh_fake_zeroconf`` (a shared directory
instead of multicast), and each node's room port is relayed by the proxy too, so
the house library replicates through the same faults. The indexer rescans every
second instead of every 15 minutes: budgets start when a file is indexed.
"""
from __future__ import annotations

import contextlib
import json
from pathlib import Path
import random
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import time
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts"), str(ROOT / "src"), str(ROOT / "tests")]
import headless_e2e as e2e
import local_api_transport
from daemon_isolation import guarded
from fakecast.receiver import FakeCastReceiver
from mesh_fault_proxy import FaultProxy

DRIVER = textwrap.dedent('''
    import json, sys
    sys.path[:0] = [{src!r}, {tests!r}]
    port, seeds = int(sys.argv[1]), tuple(json.loads(sys.argv[2]))
    import mdns_names
    friendly_name = mdns_names.friendly_name
    # One host runs every node: name each apart, without a real lookup of that name.
    mdns_names.friendly_name = lambda hostname=None: friendly_name(hostname or sys.argv[5])
    import entry_name, headless_mesh, library_index_v2, mesh_service, room_presence
    import mesh_fake_zeroconf

    mesh_fake_zeroconf.install(sys.argv[3], json.loads(sys.argv[4]))
    room_presence.is_lan_address = lambda ip: ip.startswith("127.")
    room_presence.advertise = lambda *a: (None, None)
    indexer_init = library_index_v2.LibraryIndexer.__init__

    def init(self, *a, **k):
        indexer_init(self, *a, **k)
        self.rescan_seconds = 1

    library_index_v2.LibraryIndexer.__init__ = init

    class NoEntry:  # no zeroconf from a test
        def __init__(self, *a, **k): pass
        url = None
        def apply(self, primary): pass
        def follow(self, primary): pass
        def close(self): pass

    entry_name.EntryName = NoEntry
    # Loopback stands in for the LAN; never follow the real LAN address.
    headless_mesh.mesh_address = lambda ip: ip if ip.startswith("127.") else None
    real_config, real_settings = mesh_service.MeshConfig, mesh_service.load_settings

    def config(*a, **k):
        k.update(beacon_port=port, multicast=False, seeds=seeds)
        return real_config(*a, **k)

    mesh_service.MeshConfig = config
    mesh_service.load_settings = lambda path=None: {{**real_settings(path),
        "remote_acquisition": False, "accept_acquisition": False}}
    import sc_core_daemon
    raise SystemExit(sc_core_daemon.main())
''').format(src=str(ROOT / "src"), tests=str(ROOT / "tests"))


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for(predicate, what: str, timeout: float = 15.0):
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise AssertionError(what)
        time.sleep(0.1)


class Node:
    def __init__(self, index: int, ip: str) -> None:
        self.index, self.ip = index, ip
        self.name = f"computer-{'abcde'[index]}"     # shown as smoothcast-computer-b
        self.sandbox = guarded(e2e.Sandbox(mesh=True), mesh=True)
        self.share = self.sandbox.media / "shared"
        self.share.mkdir()
        config = self.sandbox.root / "config" / e2e.paths.APP_DIR / "config.json"
        data = json.loads(config.read_text(encoding="utf-8"))
        data["library_folders"] = [{"id": f"f_{index}", "path": str(self.share),
                                    "label": f"Films {index}", "kind": "video", "shared": True}]
        config.write_text(json.dumps(data), encoding="utf-8")
        self.receiver: FakeCastReceiver | None = None
        self.proc: subprocess.Popen | None = None
        self.client = e2e.PortalClient(self.sandbox.portal_port, host=ip)

    def log(self) -> str:
        err = self.sandbox.root / "daemon.err"
        return err.read_text("utf-8", "replace")[-2000:] if err.exists() else ""


def identity_path(node: Node) -> Path:
    """The node's persisted mesh identity, to copy for a cloned-computer case."""
    return node.sandbox.root / "config" / e2e.paths.APP_DIR / "mesh_identity.json"


class Cluster:
    """``with Cluster(n) as cluster:``; ``cluster.proxy`` breaks the network.

    Nodes named in *deferred* are prepared but not started until ``start(i)``.
    """

    def __init__(self, n: int = 2, *, seed: int = 0, deferred: tuple[int, ...] = ()) -> None:
        if not 2 <= n <= 5:
            raise ValueError("a cluster is two to five nodes")
        self.proxy = FaultProxy(n, octet=random.randint(20, 250), port=_free_udp_port(), seed=seed)
        self.nodes: list[Node] = []
        self._n = n
        self._deferred = set(deferred)
        self._frozen: set[int] = set()
        self._group: tempfile.TemporaryDirectory | None = None

    def __enter__(self) -> "Cluster":
        try:
            self.proxy.start()
            self._group = tempfile.TemporaryDirectory(prefix="sc-mdns-")
            for index in range(self._n):
                node = Node(index, self.proxy.real(index))
                self.nodes.append(node)
                node.receiver = FakeCastReceiver(port=0)
                node.receiver.start()
                self.proxy.expose(index, node.sandbox.portal_port)
                if index not in self._deferred:
                    self._spawn(node)
            for node in self.nodes:
                if node.index not in self._deferred:
                    self._healthy(node)
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def _spawn(self, node: Node) -> None:
        env = {**node.sandbox.service_env(node.receiver.port), "SMOOTHCAST_PORTAL_BIND": node.ip}
        aliases = {self.proxy.real(j): self.proxy.alias(node.index, j)
                   for j in range(self._n) if j != node.index}
        node.proc = subprocess.Popen(
            [sys.executable, "-c", DRIVER, str(self.proxy.port), json.dumps(self.proxy.seeds(node.index)),
             self._group.name, json.dumps(aliases), node.name],
            cwd=node.sandbox.root, env=env, stdout=subprocess.DEVNULL,
            stderr=(node.sandbox.root / "daemon.err").open("ab"), start_new_session=True)
        node.client = e2e.PortalClient(node.sandbox.portal_port, host=node.ip)

    def _healthy(self, node: Node) -> None:
        assert e2e.wait_for_socket(node.sandbox, node.proc, 30.0), f"node {node.index}: {node.log()}"

        def login() -> bool:
            try:
                node.client.login()
                return True
            except OSError:
                return False

        wait_for(login, f"node {node.index} web room never answered: {node.log()}", 30.0)

    # -- helpers ------------------------------------------------------------------
    def status(self, node: int) -> dict:
        """The node's own ``/api/mesh`` document."""
        status, data, _ = self.nodes[node].client.request("GET", "/api/mesh")
        for _ in range(5):
            if status != 429:
                break
            time.sleep(1.0)
            status, data, _ = self.nodes[node].client.request("GET", "/api/mesh")
        assert status == 200, f"node {node}: /api/mesh returned {status}: {data}"
        return data.get("mesh", {})

    def peers(self, node: int) -> set[str]:
        """Names of the node ids this node lists, itself included."""
        return {row.get("node_id") or row.get("id") for row in self.status(node).get("nodes", [])
                if isinstance(row, dict)}

    def wait_listed(self, count: int, *, nodes=None, timeout: float = 15.0) -> None:
        wanted = range(len(self.nodes)) if nodes is None else nodes
        for index in wanted:
            starting = None

            def listed(i=index) -> bool:
                nonlocal starting
                try:
                    seen, starting = len(self.peers(i)), None
                    return seen == count
                except AssertionError as refused:
                    # A room answers a moment before its mesh does (#10344): nobody is listed yet.
                    starting = refused if ("/api/mesh returned 503" in str(refused)
                                           and "The mesh is not running" in str(refused)) else None
                    if starting is None:
                        raise
                    return False

            try:
                wait_for(listed, f"node {index} never listed {count} nodes: {self.nodes[index].log()}", timeout)
            except AssertionError:
                if starting is None:
                    raise
                raise AssertionError(f"node {index}: its mesh never started: "
                                     f"{self.nodes[index].log()}") from starting

    def add_file(self, node: int, path: Path) -> Path:
        return Path(shutil.copy(path, self.nodes[node].share))

    def library(self, node: int) -> dict:
        status, data, _ = self.nodes[node].client.request("GET", "/api/libraries")
        assert status == 200, f"node {node}: /api/libraries returned {status}: {data}"
        return data

    def shared_files(self, node: int) -> dict[tuple[str, str], list]:
        """``(origin id, title)`` -> ``[duration, size]`` for every *other* computer node lists."""
        rows = {}
        for origin in self.library(node)["origins"]:
            if origin["id"] == "local":
                continue
            for folder in origin["folders"]:
                path = f"/api/libraries/{origin['id']}/{quote(folder['label'])}"
                status, data, _ = self.nodes[node].client.request("GET", path)
                if status == 200:
                    for item in data["items"]:
                        rows[origin["id"], item["title"]] = [item.get("duration"), item.get("size")]
        return rows

    def shared_items(self, node: int) -> list[tuple[str, str, str]]:
        """``(origin id, title, content key)`` of every other computer's file node lists."""
        rows = []
        for origin in self.library(node)["origins"]:
            for folder in origin["folders"] if origin["id"] != "local" else ():
                path = f"/api/libraries/{origin['id']}/{quote(folder['label'])}"
                status, data, _ = self.nodes[node].client.request("GET", path)
                if status == 200:
                    rows += [(origin["id"], item["title"], item["id"]) for item in data["items"]]
        return rows

    def replica_facts(self, node: int) -> list[tuple]:
        """``(title, duration, size)`` of every replicated row the node holds."""
        db, = self.nodes[node].sandbox.root.glob("cache/*/replicas.sqlite3")
        with contextlib.closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)) as conn:
            return conn.execute("SELECT title, duration, size FROM rentries ORDER BY title").fetchall()

    def cast(self, node: int, media: Path) -> dict:
        """Play a file the node holds on that node's own fake receiver."""
        return local_api_transport.request(self.nodes[node].sandbox.socket_path, "play", {"media": str(media)})

    def kill(self, node: int) -> None:
        """SIGKILL the daemon and everything it started: a crash, with no goodbye."""
        target = self.nodes[node]
        if target.proc is not None and target.proc.poll() is None:
            target.proc.kill()
            target.proc.wait(10)
        target.sandbox.reap_strays()

    def freeze(self, node: int) -> None:
        """Silence, not a crash: connections are still accepted, and nothing ever answers (POSIX)."""
        self.nodes[node].proc.send_signal(signal.SIGSTOP)
        self._frozen.add(node)

    def thaw(self, node: int) -> None:
        """The silent node carries on from where it stopped, as after sleep."""
        self._frozen.discard(node)
        self.nodes[node].proc.send_signal(signal.SIGCONT)

    def stop(self, node: int) -> None:
        """A clean stop: the daemon says goodbye."""
        proc = self.nodes[node].proc
        if proc is not None and proc.poll() is None:
            if node in self._frozen:
                self.thaw(node)
            proc.terminate()
            proc.wait(30)

    def start(self, node: int) -> None:
        """Start a deferred, stopped or killed node and wait until its room answers."""
        self._spawn(self.nodes[node])
        self._healthy(self.nodes[node])

    def restart(self, node: int) -> None:
        self.stop(node)
        self._spawn(self.nodes[node])
        self._healthy(self.nodes[node])

    def close(self) -> None:
        """Stop every process this cluster started, prove none survives, remove its files."""
        survivors, failures = [], []
        for node in self.nodes:
            try:
                self.kill(node.index) if node.proc is None else self.stop(node.index)
            except subprocess.TimeoutExpired:
                self.kill(node.index)
            node.sandbox.reap_strays()
            if node.receiver is not None:
                node.receiver.stop()
            try:
                node.sandbox.close()          # also fails on any refused non-loopback socket
            except AssertionError as exc:
                failures.append(str(exc))
            # Counted after close: the sandbox's own watchdog lives until then.
            survivors += e2e.live_processes(node.sandbox.root)
        self.nodes = []
        self.proxy.close()
        if self._group is not None:
            self._group.cleanup()
        assert not survivors, f"processes outlived the cluster: {survivors}"
        assert not failures, failures
