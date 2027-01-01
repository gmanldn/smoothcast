#!/usr/bin/env python3
"""One magnet through the installed app, from a seeder on the same disposable machine (#10498).

The film and its torrent are made here. Tracker and seeder run in a network namespace of their own,
behind a route, so the worker's filter stays exactly as shipped. Their address is from the AS112
sink range: publicly routable, and used by nobody as a host. DHT is off, so no one else is asked.

The tracker also names a second peer, at a private address the filter must keep out of reach.
"""
from __future__ import annotations

import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(Path(__file__).resolve().parent), str(ROOT / "scripts")]
from deb_lifecycle import LifecycleError

NETNS, LINK = "sc-swarm", "sc-swarm0"
SEEDER = "192.31.196.10"
NEAR, FAR = "10.231.7.1", "10.231.7.2"  # the link itself: private, so denied to the worker
TRACKER_PORT, SEED_PORT, DENIED_PORT, RPC_PORT = 8080, 51413, 51414, 6800
PIECE = 64 * 1024
WAIT = 300.0


def need(value, problem: str):
    if not value:
        raise LifecycleError(problem)
    return value


def command(*args: str, timeout: float = 60) -> str:
    done = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False,
                          stdin=subprocess.DEVNULL)
    need(not done.returncode, f"{' '.join(args[:5])}: {(done.stderr or done.stdout)[-400:]}")
    return done.stdout


def torrent(name: str, data: bytes) -> tuple[bytes, str]:
    """A one-file torrent without tracker or web seed, and its info hash."""
    pieces = b"".join(hashlib.sha1(data[start:start + PIECE], usedforsecurity=False).digest()
                      for start in range(0, len(data), PIECE))
    info = b"d6:lengthi%de4:name%d:%s12:piece lengthi%de6:pieces%d:%se" % (
        len(data), len(name), name.encode("ascii"), PIECE, len(pieces), pieces)
    return b"d4:info" + info + b"e", hashlib.sha1(info, usedforsecurity=False).hexdigest()


def announce_reply() -> bytes:
    peers = b"".join(socket.inet_aton(host) + port.to_bytes(2, "big")
                     for host, port in ((SEEDER, SEED_PORT), (FAR, DENIED_PORT)))
    return b"d8:intervali60e5:peers%d:%se" % (len(peers), peers)


def serve(log: Path) -> None:
    """Tracker and the peer nobody may reach; runs inside the seeder's namespace."""
    seen = {"announces": 0, "denied_peer_connections": 0, "info_hashes": []}
    lock = threading.Lock()

    def save() -> None:
        part = log.with_suffix(".part")
        part.write_text(json.dumps(seen), encoding="ascii")
        part.replace(log)

    class Tracker(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query, encoding="latin-1")
            with lock:
                seen["announces"] += 1
                digest = query.get("info_hash", [""])[0].encode("latin-1").hex()
                if digest not in seen["info_hashes"]:
                    seen["info_hashes"].append(digest)
                save()
            body = announce_reply()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args) -> None:
            pass

    denied = socket.create_server((FAR, DENIED_PORT))

    def watch() -> None:
        while True:
            denied.accept()[0].close()
            with lock:
                seen["denied_peer_connections"] += 1
                save()
    threading.Thread(target=watch, daemon=True).start()
    server = ThreadingHTTPServer((SEEDER, TRACKER_PORT), Tracker)
    save()
    server.serve_forever()


class Swarm:
    """The seeder's namespace, its tracker and its one seeder; removed on exit."""

    def __init__(self, work: Path, film: Path):
        self.work, self.film, self.log = work, film, work / "tracker.json"
        raw, self.digest = torrent(film.name, film.read_bytes())
        self.torrent = work / "film.torrent"
        self.torrent.write_bytes(raw)
        self.errors = work / "seeder.log"

    def inside(self, *args: str) -> list[str]:
        return ["sudo", "ip", "netns", "exec", NETNS, "setpriv", "--reuid", str(os.getuid()),
                "--regid", str(os.getgid()), "--clear-groups", *args]

    def rpc(self, method: str):
        reply = command(*self.inside("curl", "--silent", "--fail", "--max-time", "5", "--data",
                                     json.dumps({"jsonrpc": "2.0", "id": "1", "method": method}),
                                     f"http://127.0.0.1:{RPC_PORT}/jsonrpc"))
        return json.loads(reply)["result"]

    def sent(self) -> int:
        """Payload bytes, by the seeder's own count."""
        return sum(int(row["uploadLength"]) for row in self.rpc("aria2.tellActive"))

    def seen(self) -> dict:
        return json.loads(self.log.read_text(encoding="ascii"))

    def __enter__(self) -> "Swarm":
        try:
            self.start()
        except BaseException:
            self.__exit__()
            raise
        return self

    def start(self) -> None:
        # The first route stays for good: with the link gone, the address leads nowhere.
        for line in (f"ip route replace unreachable {SEEDER}/32 metric 4000", f"ip netns add {NETNS}", f"ip link add {LINK} type veth peer name {LINK}p",
                     f"ip link set {LINK}p netns {NETNS}", f"ip address add {NEAR}/30 dev {LINK}",
                     f"ip link set {LINK} up", f"ip -n {NETNS} address add {FAR}/30 dev {LINK}p",
                     f"ip -n {NETNS} address add {SEEDER}/32 dev lo", f"ip -n {NETNS} link set lo up",
                     f"ip -n {NETNS} link set {LINK}p up", f"ip route add {SEEDER}/32 via {FAR}"):
            command("sudo", *line.split())
        need(f"dev {LINK} " in command("ip", "route", "get", SEEDER), "the seeder's address would leave this machine")
        need("default" not in command("sudo", "ip", "-n", NETNS, "route", "show"), "the seeder has a way out")
        for args in ([sys.executable, str(Path(__file__).resolve()), "--serve", str(self.log)],
                     ["aria2c", "--no-conf=true", "--dir=" + str(self.film.parent), "--check-integrity=true",
                      "--seed-ratio=0.0", "--enable-dht=false", "--enable-dht6=false", "--bt-enable-lpd=false",
                      "--enable-peer-exchange=false", f"--listen-port={SEED_PORT}", "--enable-rpc=true",
                      f"--rpc-listen-port={RPC_PORT}", "--file-allocation=none", str(self.torrent)]):
            with self.errors.open("ab") as log:
                subprocess.Popen(self.inside(*args), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                 start_new_session=True)
        deadline = time.monotonic() + 30
        while True:
            try:
                rows = self.rpc("aria2.tellActive")
                if self.log.exists() and rows and rows[0].get("seeder") == "true":
                    return
            except (LifecycleError, ValueError, KeyError):
                pass
            need(time.monotonic() < deadline, f"no seeder: {self.errors.read_text(errors='replace')[-600:]}")
            time.sleep(0.5)

    def __exit__(self, *_exc) -> None:
        pids = subprocess.run(["sudo", "ip", "netns", "pids", NETNS], capture_output=True, text=True,
                              timeout=30, check=False).stdout.split()
        if pids:
            subprocess.run(["sudo", "kill", "-9", *pids], capture_output=True, timeout=30, check=False)
        for line in (f"ip link del {LINK}", f"ip netns del {NETNS}"):
            subprocess.run(["sudo", *line.split()], capture_output=True, timeout=30, check=False)


def make_film(path: Path) -> Path:
    command("ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
            "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=8",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=8",
            "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path), timeout=120)
    return path


def acquire(app: str, work: Path) -> dict:
    """Set up the peer worker in a new profile, add the magnet in the room, and wait for Up Next."""
    import headless_e2e as e2e
    import paths
    folder = work / "swarm"
    (folder / "seed").mkdir(parents=True)
    film = make_film(folder / "seed" / "controlled-swarm-film.mkv")
    expected = hashlib.sha256(film.read_bytes()).hexdigest()
    try:
        with Swarm(folder, film) as swarm:
            # The app and its profile end first: nothing may look for the seeder once its network is gone.
            sandbox, process = e2e.Sandbox(), None
            try:
                tracker = f"http://{SEEDER}:{TRACKER_PORT}/announce"
                config = sandbox.root / "config" / paths.APP_DIR / "config.json"
                # The owner's own choices, as the settings page would save them.
                config.write_text(json.dumps({**json.loads(config.read_text(encoding="utf-8")),
                                              "portal_link_magnet": True}), encoding="utf-8")
                state = sandbox.root / "state" / paths.APP_DIR
                state.mkdir(parents=True, exist_ok=True)
                (state / "magnet-discovery.json").write_text(json.dumps(
                    {"dht": False, "webtorrent": False, "result_limit": 1, "trackers": [tracker]}), encoding="utf-8")
                env = {**sandbox.service_env(e2e.free_port()), "PATH": "/usr/local/bin:/usr/bin:/bin"}
                setup = subprocess.run([app, "--link-check", "--setup-peer"], env=env, cwd=sandbox.root,
                                       capture_output=True, text=True, timeout=300, check=False)
                need(json.loads(setup.stdout or "{}").get("isolation_verified") is True,
                     f"the new profile's worker did not qualify: {(setup.stdout or setup.stderr)[-600:]}")
                errors = sandbox.root / "service.err"
                with errors.open("wb") as log:
                    process = subprocess.Popen([app, "--core"], cwd=sandbox.root, env=env, stdin=subprocess.DEVNULL,
                                               stdout=log, stderr=log, start_new_session=True)
                need(e2e.wait_for_socket(sandbox, process, 90), "the installed service did not start")
                began, before = time.monotonic(), swarm.sent()
                room = e2e.PortalClient(sandbox.portal_port)
                room.login()
                need(not room.queue_ids(), "the new room's queue is not empty")
                status, reply, _ = room.request("POST", "/api/link-jobs", {
                    "url": "magnet:?xt=urn:btih:" + swarm.digest, "request_id": "controlled-swarm"})
                need(status in (200, 201, 202), f"the room refused the magnet: {status} {reply}")
                deadline, rows, state_now = time.monotonic() + WAIT, [], {}
                while time.monotonic() < deadline:
                    state_now = room.state()
                    rows = state_now.get("link_jobs") or []
                    if rows and rows[0]["stage"] in ("ready", "failed", "cancelled", "delivery_uncertain"):
                        break
                    time.sleep(1)
                ready = bool(rows) and rows[0]["stage"] == "ready" and len(state_now["queue"]) == 1
                copies = [path for path in sandbox.root.rglob("*") if path.is_file() and not path.is_symlink()
                          and path.stat().st_size == film.stat().st_size]
                found = {hashlib.sha256(path.read_bytes()).hexdigest() for path in copies}
                seen, sent = swarm.seen(), swarm.sent() - before
                receipt = {"expected_sha256": expected, "actual_sha256": found.pop() if len(found) == 1 else None,
                           "queue_ready": ready, "peer_payload_bytes": sent, "film_bytes": film.stat().st_size,
                           "tracker_announces": seen["announces"],
                           "denied_peer_connections": seen["denied_peer_connections"],
                           "seconds": round(time.monotonic() - began, 1)}
                if not ready:
                    receipt["log"] = errors.read_text(encoding="utf-8", errors="replace")[-1500:]
                    receipt["jobs"] = [{key: row.get(key) for key in ("stage", "error", "received", "total")} for row in rows]
                need(ready and receipt["actual_sha256"] == expected and sent >= film.stat().st_size
                     and seen["info_hashes"] == [swarm.digest] and seen["denied_peer_connections"] == 0,
                     f"controlled swarm: {json.dumps(receipt)}")
                return receipt
            finally:
                if process is not None:
                    e2e.stop_process(process)
                sandbox.close()
    finally:
        shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--serve", type=Path, required=True)
    serve(parser.parse_args().serve)
