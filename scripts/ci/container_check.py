#!/usr/bin/env python3
"""Build the container image and prove it does what docs/CONTAINER.md says (#9942, #9227).

    python3 scripts/ci/container_check.py                   # builds, makes two small clips, runs every check
    python3 scripts/ci/container_check.py --media ~/Films   # with your own folder, mounted read-only

Everything runs on a private container network with no way out, so no TV or speaker is contacted.
Prints one PASS or FAIL line per check and exits 1 if any failed. Removes its containers, volumes
and network; the image stays. Never pushes anything. Needs Docker on Linux.
"""
from __future__ import annotations

import argparse
import http.client
import json
import secrets
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONTAINERFILE = "packaging/container/Containerfile"
PIN = "482915"
ROOM = 8666
INDEX = "/cache/smoothcast/library_v2.sqlite3"
VIDEO = {".avi", ".m4v", ".mkv", ".mov", ".mp4", ".ts", ".webm"}
CLIPS = ("Movies/First Film (2001).mp4", "Shows/Small Show/Season 01/Small Show S01E01.mp4")


def docker(*args: str, timeout: float = 60, check: bool = True, text: str | None = None) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, input=text, check=False)
    if check and done.returncode:
        raise RuntimeError(f"docker {args[0]}: {(done.stderr or done.stdout).strip()[-600:]}")
    return done.stdout + done.stderr


def until(probe: Callable[[], object], what: str, seconds: float) -> object:
    """The first true answer of *probe*, or a failure after *seconds*."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            value = probe()
        except (OSError, http.client.HTTPException):
            value = None
        if value:
            return value
        if time.monotonic() >= deadline:
            raise AssertionError(f"{what} within {seconds:.0f} s")
        time.sleep(0.25)


class Room:
    """A guest's browser: signs in with the PIN and reads the room."""

    def __init__(self, host: str) -> None:
        self.host, self.headers = host, {"Origin": f"http://{host}:{ROOM}", "Content-Type": "application/json"}

    def ask(self, method: str, path: str, body: dict | None = None) -> tuple[int, bytes, str]:
        link = http.client.HTTPConnection(self.host, ROOM, timeout=10)
        try:
            link.request(method, path, None if body is None else json.dumps(body), self.headers)
            reply = link.getresponse()
            return reply.status, reply.read(), reply.getheader("Set-Cookie") or ""
        finally:
            link.close()

    def join(self, pin: str = PIN) -> int:
        status, raw, cookie = self.ask("POST", "/api/login", {"pin": pin, "name": "Guest"})
        if status == 200:
            self.headers |= {"Cookie": cookie.split(";", 1)[0], "X-CSRF-Token": json.loads(raw)["csrf"]}
        return status

    def count(self) -> int:
        """How many titles the shared folders hold once indexed."""
        status, raw, _ = self.ask("GET", "/api/libraries")
        origins = json.loads(raw)["origins"] if status == 200 else []
        return sum(folder.get("count") or 0 for origin in origins for folder in origin["folders"])


# Runs inside the container, where the room counts the caller as the computer that owns it.
RENAME = """
import http.client, json
room = http.client.HTTPConnection("127.0.0.1", %d, timeout=10)
head = {"Origin": "http://127.0.0.1:%d", "Content-Type": "application/json"}
room.request("POST", "/api/login", json.dumps({"pin": "%s", "name": "Owner"}), head)
reply = room.getresponse(); csrf = json.loads(reply.read())["csrf"]
head |= {"Cookie": reply.getheader("Set-Cookie").split(";", 1)[0], "X-CSRF-Token": csrf}
room.request("POST", "/api/room/rename", json.dumps({"name": "Checked room"}), head)
reply = room.getresponse(); print(reply.status, reply.read().decode())
""" % (ROOM, ROOM, PIN)


class Bench:
    """Owns the network, containers and volumes of one run."""

    def __init__(self, image: str, media: Path) -> None:
        self.image, self.media = image, media
        self.name = f"smoothcast-check-{secrets.token_hex(3)}"
        octet = 16 + secrets.randbelow(200)
        self.subnet, self.host = f"10.213.{octet}.0/29", f"10.213.{octet}.2"
        self.volumes = [f"{self.name}-{part}" for part in ("config", "cache")]

    def start(self, *options: str) -> str:
        """The documented command, on the private network instead of the home one."""
        docker("run", "-d", "--name", self.name, "--stop-timeout", "30", "--network", self.name, "--ip", self.host,
               "-e", f"SMOOTHCAST_PORTAL_BIND={self.host}", "-e", f"SMOOTHCAST_PIN={PIN}",
               "-v", f"{self.volumes[0]}:/config", "-v", f"{self.volumes[1]}:/cache",
               "-v", f"{self.media}:/media:ro", *options, self.image)
        until(lambda: Room(self.host).ask("GET", "/")[0] == 200, "the room page did not answer", 30)
        return self.logs()

    def logs(self) -> str:
        return docker("logs", self.name)

    def inside(self, *command: str, user: str = "", text: str | None = None) -> str:
        return docker("exec", *(["-i"] if text is not None else []), *(["-u", user] if user else []),
                      self.name, *command, check=False, text=text)

    def remove(self, *, volumes: bool = False) -> None:
        docker("rm", "-f", self.name, check=False)
        if volumes:
            docker("volume", "rm", "-f", *self.volumes, check=False)


def make_clips(image: str, folder: Path) -> None:
    folder.chmod(0o755)
    for index, name in enumerate(CLIPS):
        target = folder / name
        target.parent.mkdir(parents=True)
        target.parent.chmod(0o777)                          # the image's own user writes them
        docker("run", "--rm", "--network", "none", "-v", f"{target.parent}:/out", "--entrypoint", "ffmpeg", image,
               "-v", "error", "-f", "lavfi", "-i", f"testsrc=size=320x180:rate=25:duration={4 + index}",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", f"/out/{target.name}", timeout=120)


def checks(bench: Bench, expected: int) -> list[tuple[str, Callable[[], object]]]:
    room = Room(bench.host)

    def answers() -> str:
        log = bench.start()
        assert f"http://{bench.host}:{ROOM}/" in log and PIN not in log, log
        return "room page answered"

    def joins() -> None:
        assert room.join("000000") != 200, "a wrong PIN was accepted"
        assert room.join() == 200, "the right PIN was refused"

    def indexes() -> str:
        until(lambda: room.count() >= expected, f"fewer than {expected} titles indexed", 180)
        return f"{room.count()} titles"

    def confined() -> str:
        assert bench.inside("id", "-u").strip() == "1000"
        assert "Read-only" in bench.inside("touch", "/media/probe"), "the media mount is writable"
        return "uid 1000, media read-only"

    def healthy() -> None:
        until(lambda: docker("inspect", "-f", "{{.State.Health.Status}}", bench.name).strip() == "healthy",
              "the health check did not pass", 60)

    def survives() -> str:
        renamed = bench.inside("python", "-", text=RENAME)
        assert renamed.startswith("200"), renamed
        index = bench.inside("stat", "-c", "%i", INDEX)
        docker("stop", bench.name)                            # 137 means it was killed, not stopped
        code = docker("inspect", "-f", "{{.State.ExitCode}}", bench.name).strip()
        assert code == "0", f"stopping exited {code}"
        bench.remove()                                        # an update is a new container on the same volumes
        bench.start()
        assert room.join() == 200
        assert "Checked room" in room.ask("GET", "/api/status")[1].decode(), "the room name was lost"
        assert index.strip().isdigit() and bench.inside("stat", "-c", "%i", INDEX) == index, "the library index was replaced"
        until(lambda: room.count() >= expected, "the library did not come back", 60)     # it checks every file again
        return "room name and library kept in a new container"

    def other_user() -> str:
        bench.remove(volumes=True)
        bench.start("--user", "99:100")
        assert room.join() == 200
        until(lambda: room.count() >= expected, "nothing indexed as 99:100", 180)
        assert "Permission denied" not in bench.logs(), bench.logs()
        converts = bench.inside("python", "-c", "import paths; folder = paths.hls_cache_dir();"
                                "folder.mkdir(parents=True, exist_ok=True); (folder / 'probe').write_text('ok'); print('ok')")
        assert converts.strip() == "ok", f"no room for converted video: {converts}"
        return "uid 99, gid 100; can write converted video"

    def explains() -> str:
        with tempfile.TemporaryDirectory() as closed:
            Path(closed).chmod(0o555)
            said = docker("run", "--rm", "--network", "none", "--user", "1234:1234", "-v", f"{closed}:/config:ro",
                          bench.image, check=False)
        assert "/config is not writable by user 1234:1234" in said and "Traceback" not in said, said
        assert "not root" in docker("run", "--rm", "--network", "none", "--user", "0", bench.image, check=False)
        return "a closed settings folder and root are refused in one line"

    return [("room answers", answers), ("guest signs in with the PIN", joins), ("library indexes", indexes),
            ("unprivileged, media read-only", confined),
            ("health check", healthy), ("settings survive an update", survives),
            ("runs as a NAS user", other_user), ("mistakes are explained", explains)]


def run(steps: list[tuple[str, Callable[[], object]]]) -> int:
    failed = 0
    for name, step in steps:
        started = time.monotonic()
        try:
            detail = step()
            verdict = "PASS"
        except (AssertionError, RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as error:
            detail, verdict, failed = str(error)[-900:], "FAIL", failed + 1
        print(f"{verdict} {name} ({time.monotonic() - started:.1f} s){f': {detail}' if detail else ''}", flush=True)
    return failed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--image", help="check this image instead of building one")
    parser.add_argument("--media", type=Path, help="a folder of films to mount read-only")
    parser.add_argument("--build-option", action="append", default=[], help="passed to `docker build`; repeatable")
    options = parser.parse_args(argv)
    image = options.image or "smoothcast:local"
    if not options.image:
        def build() -> None:
            docker("build", *options.build_option, "-f", str(ROOT / CONTAINERFILE), "-t", image, str(ROOT), timeout=900)
        if run([("image builds", build)]):
            return 1
    with tempfile.TemporaryDirectory(prefix="smoothcast-check-") as scratch:
        media = options.media.resolve() if options.media else Path(scratch)
        if not options.media:
            make_clips(image, media)
        expected = sum(1 for path in media.rglob("*") if path.suffix.lower() in VIDEO)
        bench = Bench(image, media)
        try:
            docker("network", "create", "--internal", "--subnet", bench.subnet, bench.name)
            return 1 if run(checks(bench, expected)) else 0
        finally:
            bench.remove(volumes=True)
            docker("network", "rm", bench.name, check=False)


if __name__ == "__main__":
    sys.exit(main())
