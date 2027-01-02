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

from container_tv_app import HLS_ONLY, PLAYS_AS_IT_IS, TvApp

ROOT = Path(__file__).resolve().parents[2]
CONTAINERFILE = "packaging/container/Containerfile"
PIN = "482915"
ROOM = 8666
INDEX = "/cache/smoothcast/library_v2.sqlite3"
VIDEO = {".avi", ".m4v", ".mkv", ".mov", ".mp4", ".ts", ".webm"}
TV_APPS = 8096
SWITCH_ON = ("-e", "SMOOTHCAST_TV_APPS=1")
CLIPS = {"Movies/First Film (2001).mp4": 4, "Movies/Long Film (2003).mp4": 400,      # under five minutes is never resumed
         "Shows/Small Show/Season 01/Small Show S01E01.mp4": 5}
SUBTITLE = "1\n00:00:01,000 --> 00:00:04,000\nThe first line.\n\n2\n00:01:00,000 --> 00:01:04,000\nHalf way.\n"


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
# What an app asks everybody at home to find a server, sent from another container to this network's broadcast
# address: Docker's own firewall drops 255.255.255.255 on a network with no way out.
FIND = """
import socket, sys
app = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
app.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1); app.settimeout(5)
app.sendto(b"Who is JellyfinServer?", (sys.argv[1], 7359)); print(app.recvfrom(1024)[0].decode())
"""
HOLD = "import socket, time; taken = socket.create_server(('0.0.0.0', %d)); print('held', flush=True); time.sleep(600)" % TV_APPS


class Bench:
    """Owns the network, containers and volumes of one run."""

    def __init__(self, image: str, media: Path, *, own_media: bool = False) -> None:
        self.image, self.media, self.own_media = image, media, own_media
        self.name = f"smoothcast-check-{secrets.token_hex(3)}"
        octet = 16 + secrets.randbelow(200)
        self.subnet, self.host = f"10.213.{octet}.0/29", f"10.213.{octet}.2"
        self.everybody = f"10.213.{octet}.7"
        self.place = ["--network", self.name, "--ip", self.host]
        self.volumes = [f"{self.name}-{part}" for part in ("config", "cache")]
        self.holder = f"{self.name}-holder"

    def start(self, *options: str) -> str:
        """The documented command, on the private network instead of the home one."""
        docker("run", "-d", "--name", self.name, "--stop-timeout", "30", *self.place,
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

    def stop(self) -> str:
        started = time.monotonic()
        docker("stop", self.name)
        code = docker("inspect", "-f", "{{.State.ExitCode}}", self.name).strip()
        assert code == "0", f"stopping exited {code}"         # 137 means it was killed after the 30 s it is given
        return f"stopped in {time.monotonic() - started:.1f} s"

    def remove(self, *, volumes: bool = False) -> None:
        docker("rm", "-fv", self.name, check=False)
        if volumes:
            docker("volume", "rm", "-f", *self.volumes, check=False)


def make_clips(image: str, folder: Path) -> None:
    folder.chmod(0o755)
    for index, (name, seconds) in enumerate(CLIPS.items()):
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.parent.chmod(0o777)                          # the image's own user writes them
        docker("run", "--rm", "--network", "none", "-v", f"{target.parent}:/out", "--entrypoint", "ffmpeg", image,
               "-v", "error", "-f", "lavfi", "-i", f"testsrc=size=320x180:rate=10:duration={seconds}",
               "-f", "lavfi", "-i", f"sine=frequency={440 + 110 * index}:duration={seconds}",
               "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", f"/out/{target.name}", timeout=120)
    (folder / "Movies/Long Film (2003).en.srt").write_text(SUBTITLE, encoding="utf-8")


def checks(bench: Bench, expected: int) -> list[tuple[str, Callable[[], object]]]:
    room, tv = Room(bench.host), TvApp(bench.host, TV_APPS)
    watched: dict[str, float] = {}

    def answers() -> str:
        log = bench.start()
        assert f"http://{bench.host}:{ROOM}/" in log and PIN not in log and "TV apps: off." in log, log
        try:
            tv.send("GET", "/System/Info/Public")
        except ConnectionError:
            return "room page answered; TV apps off until asked for"
        raise AssertionError("TV apps answer although nobody switched them on")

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
        bench.stop()
        bench.remove()                                        # an update is a new container on the same volumes
        bench.start()
        assert room.join() == 200
        assert "Checked room" in room.ask("GET", "/api/status")[1].decode(), "the room name was lost"
        assert index.strip().isdigit() and bench.inside("stat", "-c", "%i", INDEX) == index, "the library index was replaced"
        until(lambda: room.count() >= expected, "the library did not come back", 60)     # it checks every file again
        owners = bench.inside("python", "-c", "import sqlite3; print(sqlite3.connect('file:%s?mode=ro', uri=True)"
                              ".execute('select count(distinct folder_id) from folder_state').fetchone()[0])" % INDEX).strip()
        assert owners == "1", f"the one media folder is indexed as {owners}: films vanish after a restart"
        return "room name and library kept in a new container"

    def tv_ready() -> None:
        until(lambda: tv.send("GET", "/System/Info/Public")[0] == 200, "the TV apps service did not answer", 30)

    def first_picture(url: str) -> None:
        """Decode one frame of what the app was told to play, inside the container, where FFmpeg is."""
        said = bench.inside("ffmpeg", "-v", "error", "-i", f"http://{bench.host}:{TV_APPS}{url}", "-frames:v", "1", "-f", "null", "-")
        assert not said.strip(), f"no picture: {said[-300:]}"

    def tv_plays() -> str:
        bench.stop()
        bench.remove()
        began = time.monotonic()
        log = bench.start(*SWITCH_ON)
        page = time.monotonic() - began
        assert f"enter http://<this computer's address>:{TV_APPS} " in log and "host networking" in log, log
        tv_ready()
        assert tv.sign_in("Ana", "000000") == 401 and tv.sign_in("Ana", PIN) == 200
        films = until(tv.films, "no films listed", 60)
        assert isinstance(films, list)
        film, length = max(((row["Id"], row["RunTimeTicks"] / 1e7) for row in films), key=lambda row: row[1])
        source, session = tv.open(film, PLAYS_AS_IT_IS)
        tv.report("", film, session, 0)
        first_picture(tv.stream(film, source))
        picture = time.monotonic() - began
        whole, middle = tv.stream(film, source), source["Size"] // 2
        assert tv.part(whole, 0) != tv.part(whole, middle)
        words = tv.subtitle(film, source)
        assert bench.own_media or (words and "Half way." in words), f"wrong subtitle: {words!r}"
        tv.report("/Progress", film, session, length / 2)
        tv.report("/Stopped", film, session, length / 2)
        watched[film] = length / 2
        converted, _session = tv.open(film, HLS_ONLY)
        first_picture(converted["TranscodingUrl"])
        return (f"{len(films)} films; page after {page:.1f} s, first picture after {picture:.1f} s; jump, "
                f"{'subtitle, ' if words else ''}converted film")

    def tv_resumes() -> str:
        """The same app, never signed in again, after an update that happens while a film is being converted."""
        stopped = bench.stop()
        bench.remove()
        bench.start(*SWITCH_ON)
        tv_ready()
        until(lambda: watched.keys() <= tv.resumes().keys(), "nothing to go on watching", 60)
        kept = tv.resumes()
        assert all(abs(kept[film] - at) < 2 for film, at in watched.items()), f"{kept} instead of {watched}"
        return f"{stopped}; still signed in, goes on at {', '.join(f'{at:.0f} s' for at in watched.values())}"

    def tv_finds() -> str:
        said = docker("run", "--rm", "--network", bench.name, "--entrypoint", "python", bench.image, "-c", FIND,
                      bench.everybody, check=False)
        assert f'"http://{bench.host}:{TV_APPS}"' in said, said
        return "a broadcast is answered with the address"

    def port_is_taken() -> str:
        bench.remove()
        docker("run", "-d", "--name", bench.holder, *bench.place, "--entrypoint", "python", bench.image, "-c", HOLD)
        until(lambda: "held" in docker("logs", bench.holder), "the other server did not start", 20)
        home, bench.place = bench.place, ["--network", f"container:{bench.holder}"]
        try:
            log = bench.start(*SWITCH_ON)
            assert f"NOT STARTED. Port {TV_APPS} is already used" in log and "SMOOTHCAST_TV_APPS_PORT" in log, log
            bench.remove()
            bench.start(*SWITCH_ON, "-e", f"SMOOTHCAST_TV_APPS_PORT={TV_APPS + 1}")
            beside = TvApp(bench.host, TV_APPS + 1)
            until(lambda: beside.send("GET", "/System/Info/Public")[0] == 200, "the other port did not answer", 30)
        finally:
            bench.remove()
            docker("rm", "-fv", bench.holder, check=False)
            bench.place = home
        return "said in the log, the room still answers; works on the next port"

    def nothing_to_play() -> str:
        with tempfile.TemporaryDirectory() as empty:
            Path(empty).chmod(0o755)
            bench.remove(volumes=True)
            media, bench.media = bench.media, Path(empty)
            try:
                log = bench.start(*SWITCH_ON)
                assert "/media is empty" in log, log
                tv_ready()
                assert tv.sign_in("Ana", PIN) == 200 and tv.films() == []
            finally:
                bench.media = media
        return "the log says so; the room and the app show an empty library"

    def other_user() -> str:
        bench.remove(volumes=True)
        bench.start("--user", "99:100", *SWITCH_ON)
        assert room.join() == 200
        until(lambda: room.count() >= expected, "nothing indexed as 99:100", 180)
        assert "Permission denied" not in bench.logs(), bench.logs()
        converts = bench.inside("python", "-c", "import paths; folder = paths.hls_cache_dir();"
                                "folder.mkdir(parents=True, exist_ok=True); (folder / 'probe').write_text('ok'); print('ok')")
        assert converts.strip() == "ok", f"no room for converted video: {converts}"
        tv_ready()
        assert tv.sign_in("Ana", PIN) == 200
        films = until(tv.films, "no films listed as 99:100", 60)
        assert isinstance(films, list)
        first_picture(tv.open(films[0]["Id"], HLS_ONLY)[0]["TranscodingUrl"])
        return "uid 99, gid 100; converts a film for a TV app"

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
            ("a TV app plays a film", tv_plays), ("a TV app goes on after an update", tv_resumes),
            ("a TV app finds the room", tv_finds), ("port 8096 is taken", port_is_taken),
            ("no films mounted", nothing_to_play),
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
        bench = Bench(image, media, own_media=bool(options.media))
        try:
            docker("network", "create", "--internal", "--subnet", bench.subnet, bench.name)
            return 1 if run(checks(bench, expected)) else 0
        finally:
            docker("rm", "-fv", bench.holder, check=False)
            bench.remove(volumes=True)
            docker("network", "rm", bench.name, check=False)


if __name__ == "__main__":
    sys.exit(main())
