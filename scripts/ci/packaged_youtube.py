#!/usr/bin/env python3
"""YouTube search and a pasted link in a freshly installed .deb, with nothing set up (#10696).

    packaged_youtube.py --package FILE.deb --target debian-13 --commit SHA --report OUT.json

Runs only on a disposable hosted Linux worker, as an ordinary user with passwordless sudo. It does
what a new user does: a plain ``apt install``, open the app, search in Find, paste a link. No setup
command, setting or other program is used. The app must prepare its own isolated worker, find the
film, download it through the sandbox and put it in Up Next.

Then the host sets up BitTorrent, which moves every download to the other launcher, and it all has
to work again. Last, with the app closed, hostile_link_tools.py attacks from inside the sandbox.

YouTube is replaced by ``fixture_youtube.py`` in a network namespace of this machine, behind a
route, as in ``controlled_swarm.py``. Its address is from the AS112 sink range: publicly routable,
so the worker's egress policy stays exactly as shipped, and used by nobody as a host.
The names are pointed at it in /etc/hosts and in a resolver of its own, and its throwaway certificate
is added to the installed certificate list; all three are put back. Nothing starts unless every name
leads to it, so YouTube is never contacted. This proves the packages, not what YouTube answers today.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(Path(__file__).resolve().parent), str(ROOT / "scripts"), str(ROOT / "src")]
import fixture_youtube as fixture
import hostile_link_tools
from deb_lifecycle import LifecycleError, require_disposable, run_command

SCHEMA = "smoothcast-packaged-youtube/1"
ADDRESS, NETNS, LINK = "192.31.196.20", "sc-youtube", "sc-youtube0"
NEAR, FAR = "10.231.8.1", "10.231.8.2"
RESOLVER = Path("/etc/resolv.conf")
NAMES = ("youtube.com", "googleapis.com", "ytimg.com", "googlevideo.com", "ggpht.com")  # and all below them
APP = "/usr/bin/smoothcast"
YTDLP = "/usr/lib/smoothcast/yt-dlp"
QUICKJS = "/usr/bin/qjs"
OWN_QUICKJS = "/usr/lib/smoothcast/qjs"  # where the system's is too old (#10703)
CERTIFICATES = Path("/usr/lib/smoothcast/_internal/certifi/cacert.pem")
READY_WAIT, DOWNLOAD_WAIT = 120.0, 180.0
STEPS = ("plain_install_brings_everything", "ready_without_setup", "search_finds_the_film",
         "pasted_link_reaches_up_next", "the_last_check_knows_films", "works_after_bittorrent_setup", "hostile_tools_stay_confined")


def need(value, problem: str):
    if not value:
        raise LifecycleError(problem)
    return value


def command(*args: str) -> str:
    done = run_command(list(args))
    need(done.returncode == 0, f"{' '.join(args[:5])}: {(done.stderr or done.stdout)[-600:]}")
    return done.stdout


def wait(condition, seconds: float):
    deadline = time.monotonic() + seconds
    while not (value := condition()) and time.monotonic() < deadline:
        time.sleep(1.0)
    return value


def asked_by_name(name: str, kind: int) -> bytes:
    """The system resolver's whole reply, without /etc/hosts: the BitTorrent worker knows only this way."""
    server = next(line.split()[1] for line in RESOLVER.read_text(encoding="ascii").splitlines()
                  if line.startswith("nameserver "))
    labels = b"".join(bytes([len(part)]) + part.encode("ascii") for part in name.split("."))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as query:
        query.settimeout(3)
        query.connect((server, 53))
        query.send(b"\x10\x96\x01\0\0\x01" + bytes(6) + labels + b"\0" + kind.to_bytes(2, "big") + b"\0\x01")
        return query.recv(4096)


def leads_only_here(name: str) -> bool:
    """One IPv4 answer, ours, and no IPv6 answer."""
    try:
        four, six = asked_by_name(name, 1), asked_by_name(name, 28)
    except (OSError, StopIteration):
        return False
    return four[6:8] == b"\0\x01" and four[-4:] == socket.inet_aton(ADDRESS) and six[6:8] == b"\0\0"


class Stand:
    """The stand-in for YouTube and the two files that lead to it, for as long as it is open."""

    def __init__(self, work: Path):
        self.work, self.folder, self.process = work, work / "fixture", None
        self.kept = {path: work / name for path, name in (
            (Path("/etc/hosts"), "hosts"), (RESOLVER, "resolv.conf"), (CERTIFICATES, "cacert.pem"))}

    def __enter__(self) -> "Stand":
        self.folder.mkdir()
        encode = ("ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "lavfi")
        command(*encode, "-i", f"testsrc2=size=640x360:rate=25:duration={fixture.SECONDS}", "-c:v", "libx264",
                "-preset", "veryfast", "-pix_fmt", "yuv420p", str(self.folder / "video.mp4"))
        command(*encode, "-i", f"sine=frequency=440:sample_rate=48000:duration={fixture.SECONDS}", "-c:a", "aac",
                str(self.folder / "audio.m4a"))
        command("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                "-keyout", str(self.folder / "key.pem"), "-out", str(self.folder / "cert.pem"),
                "-subj", "/CN=SmoothCast fixture", "-addext",
                "subjectAltName=" + ",".join("DNS:" + name for name in fixture.HOSTS))
        for path, copy in self.kept.items():
            shutil.copyfile(path, copy)
        try:
            for line in (f"ip netns add {NETNS}", f"ip link add {LINK} type veth peer name {LINK}p",
                         f"ip link set {LINK}p netns {NETNS}", f"ip address add {NEAR}/30 dev {LINK}",
                         f"ip link set {LINK} up", f"ip -n {NETNS} address add {FAR}/30 dev {LINK}p",
                         f"ip -n {NETNS} address add {ADDRESS}/32 dev lo", f"ip -n {NETNS} link set lo up",
                         f"ip -n {NETNS} link set {LINK}p up", f"ip route add {ADDRESS}/32 via {FAR}"):
                command("sudo", *line.split())
            self.append(Path("/etc/hosts"), "".join(f"{ADDRESS} {name}\n" for name in fixture.HOSTS))
            self.resolver_of_our_own()
            # Nothing may run before this holds: otherwise the app would ask the real YouTube.
            need(wait(lambda: all(map(leads_only_here, fixture.HOSTS)), 15), "the resolver still leads to YouTube")
            self.append(CERTIFICATES, (self.folder / "cert.pem").read_text(encoding="ascii"))
            with (self.folder / "server.log").open("wb") as log:
                self.process = subprocess.Popen(
                    ["sudo", "ip", "netns", "exec", NETNS, sys.executable, str(Path(fixture.__file__)), "--address", ADDRESS,
                     "--folder", str(self.folder)], stdin=subprocess.DEVNULL, stdout=log, stderr=log)
            need(wait((self.folder / "ready").exists, 15), "the stand-in for YouTube did not start: "
                 + (self.folder / "server.log").read_text(errors="replace")[-600:])
        except BaseException:
            self.__exit__()
            raise
        return self

    def resolver_of_our_own(self) -> None:
        """A program in a network namespace does not use /etc/hosts. It asks the resolver, so that has to know too."""
        before = next(line.split()[1] for line in RESOLVER.read_text(encoding="ascii").splitlines()
                      if line.startswith("nameserver "))
        command("sudo", "dnsmasq", "--conf-file=/dev/null", "--no-resolv", "--no-hosts", f"--server={before}", "--filter-AAAA",
                "--listen-address=127.0.0.1", "--bind-interfaces", f"--pid-file={self.work / 'dns.pid'}",
                *(f"--address=/{name}/{ADDRESS}" for name in NAMES))
        done = subprocess.run(["sudo", "tee", str(RESOLVER)], input="nameserver 127.0.0.1\n", text=True, timeout=30,
                              stdout=subprocess.DEVNULL, check=False)
        need(done.returncode == 0, f"could not change {RESOLVER}")

    def append(self, path: Path, text: str) -> None:
        done = subprocess.run(["sudo", "tee", "-a", str(path)], input="\n" + text, text=True, timeout=30,
                              stdout=subprocess.DEVNULL, check=False)
        need(done.returncode == 0, f"could not change {path}")

    def __exit__(self, *_exc) -> None:
        if self.process is not None:
            run_command(["sudo", "pkill", "-f", str(Path(fixture.__file__))])
            self.process.wait(15)
        run_command(["sudo", "pkill", "-F", str(self.work / "dns.pid")])
        for line in (f"ip link del {LINK}", f"ip netns del {NETNS}"):
            run_command(["sudo", *line.split()])
        for path, copy in self.kept.items():
            run_command(["sudo", "cp", "--no-preserve=mode,ownership", str(copy), str(path)])

    def asked(self) -> list[str]:
        log = self.folder / "requests.jsonl"
        return [json.loads(line)[2] for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


class Room:
    """The installed app in a profile of its own, started as its launcher starts it."""

    def __init__(self, *, torrents: bool = False) -> None:
        import headless_e2e as e2e
        self.torrents = torrents
        self.e2e, self.sandbox, self.process = e2e, e2e.Sandbox(), None
        self.errors = self.sandbox.root / "service.err"

    def __enter__(self) -> "Room":
        config = next((self.sandbox.root / "config").glob("*/config.json"))
        # Nothing about YouTube: only the looking for receivers on this network is off.
        config.write_text(json.dumps({**json.loads(config.read_text(encoding="utf-8")), "survey_scan": False}),
                          encoding="utf-8")
        env = {**self.sandbox.service_env(self.e2e.free_port()), "PATH": "/usr/local/bin:/usr/bin:/bin"}
        del env["SMOOTHCAST_TEST_CONTEXT"], env["SMOOTHCAST_RECEIVER"]  # with the first, nothing prepares itself
        try:
            if self.torrents:  # what the button in Settings does
                done = subprocess.run([APP, "--link-check", "--setup-peer"], env=env, cwd=self.sandbox.root, text=True,
                                      stdin=subprocess.DEVNULL, capture_output=True, timeout=180, check=False)
                need(done.returncode == 0, f"BitTorrent setup: {done.stdout[-1200:]}")
            with self.errors.open("wb") as log:
                self.process = subprocess.Popen([APP, "--core"], cwd=self.sandbox.root, env=env,
                                                stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                                start_new_session=True)
            need(self.e2e.wait_for_socket(self.sandbox, self.process, 90), "the installed app did not start: " + self.log())
            self.client = self.e2e.PortalClient(self.sandbox.portal_port)
            self.client.login()
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_exc) -> None:
        if self.process is not None:
            self.e2e.stop_process(self.process)
        self.sandbox.close()

    def log(self) -> str:
        return self.errors.read_text(encoding="utf-8", errors="replace")[-2000:] if self.errors.exists() else ""

    def post(self, path: str, body: dict) -> dict:
        status, reply, _ = self.client.request("POST", path, body)
        need(status in (200, 201, 202), f"{path}: {status} {reply}; {self.log()}")
        return reply


class Check:
    def __init__(self, package: Path, target: str, work: Path):
        self.package, self.target, self.work = package, target, work
        self.facts: dict[str, object] = {}

    def plain_install_brings_everything(self) -> None:
        command("sudo", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", str(self.package))
        size = Path(YTDLP).stat().st_size
        self.facts.update(ytdlp_bytes=size, ytdlp_version=command(YTDLP, "--version").strip())
        need(size <= 16 << 20, f"yt-dlp has {size} bytes: the isolation check would refuse it")
        quickjs = OWN_QUICKJS if self.target == "ubuntu-24.04" else QUICKJS
        self.facts["quickjs_bytes"] = Path(quickjs).stat().st_size
        # Without a link it prints what it found and stops. This runs the real JavaScript program.
        done = run_command([YTDLP, "--ignore-config", "-v", "--js-runtimes", "quickjs:" + quickjs])
        header = [line for line in (done.stdout + done.stderr).splitlines() if line.startswith("[debug] ")]
        self.facts["ytdlp_header"] = header
        need(any("JS runtimes: quickjs-" in line for line in header), f"yt-dlp has no JavaScript: {header}")
        need(any("yt_dlp_ejs-" in line for line in header), f"yt-dlp has no solver scripts: {header}")

    def ready_without_setup(self) -> None:
        state: dict = {}

        def ready() -> bool:
            state.update(self.room.client.state())
            return bool(state.get("link_search_available") and (state.get("link_capabilities") or {}).get("youtube"))
        began = time.monotonic()
        need(wait(ready, READY_WAIT), "YouTube was not ready by itself: " + json.dumps(
            {key: state.get(key) for key in ("link_search_available", "link_capabilities", "link_owner_enabled",
                                             "link_local_prerequisites", "link_worker_blocked")}) + self.room.log())
        self.facts["ready_seconds"] = round(time.monotonic() - began, 1)

    def search_finds_the_film(self) -> None:
        reply = self.room.post("/api/search/youtube", {"q": "smoothcast fixture"})
        self.facts["search"] = rows = reply.get("results")
        need(isinstance(rows, list) and [row.get("id") for row in rows] == [fixture.VIDEO]
             and rows[0].get("title") == fixture.TITLE, f"the search answered {reply}")

    def pasted_link_reaches_up_next(self) -> None:
        job = self.room.post("/api/link-jobs", {"url": f"https://www.youtube.com/watch?v={fixture.VIDEO}",
                                                "request_id": "packaged-youtube-check"})["id"]
        row: dict = {}

        def ended() -> bool:
            row.update(next((item for item in self.room.client.state().get("link_jobs") or [] if item["id"] == job), {}))
            return row.get("stage") in ("ready", "failed", "cancelled", "delivery_uncertain")
        wait(ended, DOWNLOAD_WAIT)
        need(row.get("stage") == "ready" and len(self.room.client.queue_ids()) == 1, f"the link ended as {row}: {self.room.log()}")
        films = {hashlib.sha256(path.read_bytes()).hexdigest(): path for path in self.room.sandbox.root.rglob("*.mp4")
                 if path.is_file() and not path.is_symlink()}
        need(len(films) == 1, f"expected one film, found {sorted(map(str, films.values()))}")
        kinds = command("ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0",
                        str(*films.values())).split()
        need(sorted(kinds) == ["aac", "h264"], f"the film has {kinds}")
        self.facts["film_streams"] = sorted(kinds)

    def worker(self) -> tuple[Path, Path]:
        """The start file that the app made for itself, and the FFprobe it uses."""
        return next(path for path in self.room.sandbox.root.rglob("link-sandbox") if path.is_file()), Path("/usr/bin/ffprobe")

    def the_last_check_knows_films(self) -> None:
        """The app's own check of a finished download, through the installed worker: what YouTube may
        give passes, and a text that names such a file does not."""
        import link_acquisition
        provider = link_acquisition.CommandProvider(launcher=str(self.worker()[0]))
        provider.probe = str(self.worker()[1])
        film = next(path for path in self.room.sandbox.root.rglob("*.mp4") if path.is_file())
        with tempfile.TemporaryDirectory(dir=self.room.sandbox.root) as name:
            folder = Path(name)
            shutil.copyfile(film, folder / "film.mp4")
            make = ("ffmpeg", "-loglevel", "error", "-nostdin", "-i", str(folder / "film.mp4"))
            for end, options in {"film.mkv": "-c copy", "part.ts": "-c copy", "sound.m4a": "-vn -c copy",
                                 "film.webm": "-t 2 -c:v libvpx -deadline realtime -c:a libopus"}.items():
                command(*make, *options.split(), str(folder / end))
            (folder / "list.mp4").write_text("ffconcat version 1.0\nfile film.mp4\n", encoding="ascii")
            (folder / "playlist.mp4").write_text("#EXTM3U\n#EXT-X-TARGETDURATION:60\n#EXTINF:60,\npart.ts\n#EXT-X-ENDLIST\n",
                                                 encoding="ascii")
            (folder / "text.mp4").write_text("Only words.\n" * 200, encoding="ascii")
            found = {}
            for path in sorted(folder.iterdir()):
                began = time.monotonic()
                try:
                    provider._verify_media(path, folder, lambda: False)
                    answer = "accepted"
                except link_acquisition.LinkError as refused:
                    answer = str(refused)
                found[path.name] = [answer, round(time.monotonic() - began, 2)]
        self.facts["last_check"] = found
        for name, (answer, _seconds) in found.items():
            wanted = "accepted" if Path(name).stem in ("film", "part", "sound") else "The acquired file has no readable audio or video stream."
            need(answer == wanted, f"{name}: {answer}")

    def works_after_bittorrent_setup(self) -> None:
        self.room.__exit__()
        with Room(torrents=True) as self.room:
            self.ready_without_setup()
            self.search_finds_the_film()
            self.pasted_link_reaches_up_next()
            self.the_last_check_knows_films()

    def hostile_tools_stay_confined(self) -> None:
        self.facts["hostile"] = hostile_link_tools.check()

    def execute(self) -> dict:
        steps, details = dict.fromkeys(STEPS, "not_run"), {}

        def step(name: str) -> bool:
            try:
                getattr(self, name)()
                steps[name] = "pass"
            except (LifecycleError, OSError, KeyError, ValueError, AssertionError, subprocess.SubprocessError) as exc:
                steps[name], details[name] = "fail", f"{type(exc).__name__}: {exc}"
            return steps[name] == "pass"
        if step(STEPS[0]):
            try:
                with Stand(self.work) as stand, Room() as self.room:
                    for name in STEPS[1:-1]:
                        if not step(name):
                            break
                    self.facts["asked"] = stand.asked()
            except (LifecycleError, OSError, AssertionError, subprocess.SubprocessError) as exc:
                details["start"] = f"{type(exc).__name__}: {exc}"
            step(STEPS[-1])  # the app is closed: this exchanges its yt-dlp for a while
        return {"ok": not details and set(steps.values()) == {"pass"}, "steps": steps, "details": details, **self.facts}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--target", required=True, choices=("debian-13", "ubuntu-24.04", "ubuntu-26.04"))
    parser.add_argument("--commit", required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        require_disposable(dict(os.environ))
        need(os.geteuid() != 0, "run as the ordinary user the app would run as")
    except LifecycleError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    package = args.package.resolve()
    with tempfile.TemporaryDirectory(prefix="sc-youtube-", dir="/var/tmp") as work:
        report = {"schema": SCHEMA, "target": args.target, "commit": args.commit,
                  "sha256": hashlib.sha256(package.read_bytes()).hexdigest(),
                  **Check(package, args.target, Path(work)).execute()}
    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    args.report.write_text(text, encoding="utf-8")
    print(text)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
