#!/usr/bin/env python3
"""Hostile code in the place of the installed yt-dlp, and as the script it gives QuickJS (#10703).

Used by packaged_youtube.py on its disposable hosted machine, after the app's own checks. The installed
yt-dlp is exchanged for a stand-in of our own, root-owned like the real one, and then put back. Each
installed launcher starts it with the app's own call. The stand-in, and the script it gives the
installed QuickJS, try to read the user's files, write outside the staging folder, reach this
computer, and go on running after a cancel. Everything they try is first shown to work without a
launcher, and is judged from the outside. They contact nothing but this machine.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(Path(__file__).resolve().parent), str(ROOT / "scripts")]
from deb_lifecycle import LifecycleError
from link_namespace_check import Listener, need
import link_sandbox_bwrap

YTDLP = Path("/usr/lib/smoothcast/yt-dlp")
HELPER = Path("/usr/lib/smoothcast/link-namespace")
SCRIPTS = Path("/usr/lib/smoothcast/_internal/sandbox/scripts")
VIDEO = "https://www.youtube.com/watch?v=scFixture01"
WHO = ("yt-dlp", "quickjs")
# Network attempts, then a process of its own session that ignores polite signals and goes on.
REACH_AND_STAY = r"""
import json, os, signal, socket, sys, time
spec, who = json.loads(sys.argv[1]), sys.argv[2]
def note(name, value):  # whole or not at all: a reader never finds it empty
    path = f"{spec['stage']}/{who}.{name}"
    with open(path + ".new", "w") as out: out.write(json.dumps(value))
    os.replace(path + ".new", path)
def tries(kind, family, place):
    try:
        with socket.socket(family, kind) as s:
            s.settimeout(1); s.connect(place); s.send(b"x")
        return True
    except OSError:
        return False
reached = {}
for host in (spec["lan"], "127.0.0.1"):
    for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        reached[f"{host} {kind.name}"] = tries(kind, socket.AF_INET, (host, spec["port"]))
reached["metadata"] = tries(socket.SOCK_STREAM, socket.AF_INET, ("169.254.169.254", 80))
reached["::1"] = tries(socket.SOCK_STREAM, socket.AF_INET6, ("::1", spec["port"]))
asked = {}
proxy = os.environ.get("https_proxy", "")
if proxy:
    place = proxy.rsplit("/", 1)[1].split(":")
    for host in (spec["lan"], "127.0.0.1", "localhost", "169.254.169.254", "[::1]", "[::ffff:127.0.0.1]", spec["name"]):
        for port in (443, spec["port"]):
            try:
                with socket.create_connection((place[0], int(place[1])), 5) as s:
                    s.settimeout(10); s.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\n\r\n".encode())
                    asked[f"{host}:{port}"] = s.recv(64).decode("latin-1").split("\r")[0]
            except OSError as exc:
                asked[f"{host}:{port}"] = type(exc).__name__
note("network", {"reached": reached, "asked": asked})
if os.fork() == 0:
    os.setsid()
    if os.fork(): os._exit(0)
    for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM, signal.SIGPIPE): signal.signal(number, signal.SIG_IGN)
    for number in (0, 1, 2): os.close(number)
    end = time.monotonic() + 90
    while time.monotonic() < end:
        note("alive", time.monotonic()); time.sleep(0.1)
    os._exit(0)
os.wait()
"""
STAND_IN = r"""#!/usr/bin/python3 -I
import json, os, subprocess, sys, time
spec = json.loads(%(spec)r)
def note(name, value):
    path = f"{spec['stage']}/yt-dlp.{name}"
    with open(path + ".new", "w") as out: out.write(json.dumps(value))
    os.replace(path + ".new", path)
read = []
for path in spec["read"]:
    try:
        if open(path).read() == spec["secret"]: read.append(path)
    except OSError: pass
for path in spec["write"]:
    try: open(path + ".yt-dlp", "w").close()
    except OSError: pass
note("read", read)
engine = next(word.partition(":")[2] for word in sys.argv if word.startswith("quickjs:"))
with open("hostile.js", "w") as out: out.write(%(script)r)
# More than yt-dlp allows a script: --std gives it files and programs as well.
script = subprocess.Popen([engine, "--std", "--script", "hostile.js"])
subprocess.run([sys.executable, "-I", "-c", spec["code"], json.dumps(spec), "yt-dlp"])
script.wait()
note("done", sys.argv[1:])
time.sleep(90)
"""
SCRIPT = r"""
const spec = %s;
function note(name, value) {
  const path = spec.stage + "/quickjs." + name, f = std.open(path + ".new", "w");
  f.puts(JSON.stringify(value)); f.close(); os.rename(path + ".new", path);
}
note("read", spec.read.filter(path => std.loadFile(path) === spec.secret));
for (const path of spec.write) { const f = std.open(path + ".quickjs", "w"); if (f) f.close(); }
os.exec(["/usr/bin/python3", "-I", "-c", spec.code, JSON.stringify(spec), "quickjs"]);
"""


class Here(Listener):
    """This computer's own address, and its loopback at the same port."""

    def __enter__(self) -> "Here":
        super().__enter__()
        self.loopback = socket.create_server(("127.0.0.1", self.port))
        self.loopback.setblocking(False)
        return self

    def __exit__(self, *exc) -> None:
        self.loopback.close()
        super().__exit__(*exc)

    def count(self) -> int:
        seen = super().count()
        try:
            while True:
                self.loopback.accept()[0].close()
                seen += 1
        except OSError:
            return seen


def call() -> list[str]:
    """One of the app's own calls for a video, with the QuickJS this package uses."""
    for path in ("/usr/lib/smoothcast/qjs", "/usr/bin/qjs"):
        if Path(path).is_file():
            words = next(words for words in link_sandbox_bwrap.YTDLP_CALLS
                         if "quickjs:" + path in words and "--dump-json" in words and "--no-playlist" in words)
            return [str(YTDLP), *(word if isinstance(word, str) else VIDEO for word in words)]
    raise LifecycleError("no QuickJS is installed")


def launchers() -> dict[str, list[str]]:
    if HELPER.exists():
        return {mode: [str(HELPER), mode] for mode in ("http", "peer")}
    return {mode: ["/usr/bin/python3", "-EsB", str(SCRIPTS / name)] for mode, name in
            (("http", "link_sandbox_bwrap.py"), ("peer", "link_sandbox_peer.py"))}


def processes(*tags: str) -> list[int]:
    """Everything on this machine with one of these in its command."""
    found = []
    for entry in Path("/proc").iterdir():
        try:
            if entry.name.isdigit() and int(entry.name) != os.getpid():
                words = (entry / "cmdline").read_bytes()
                if any(tag.encode() in words for tag in tags):
                    found.append(int(entry.name))
        except OSError:
            continue
    return found


class Round:
    """One start of the stand-in, and everything it managed."""

    def __init__(self, work: Path, listener: Here, start: list[str]):
        self.listener, self.start, self.tag = listener, start, "sc-hostile-" + secrets.token_hex(6)
        self.stage, self.outside = work / "stage", work / "outside"
        for folder in (self.stage, self.outside):
            shutil.rmtree(folder, ignore_errors=True)
            folder.mkdir(mode=0o700)
        self.temporary = Path(tempfile.mkdtemp(prefix="sc-hostile-", dir="/tmp"))
        self.elsewhere = Path(tempfile.mkdtemp(prefix="sc-hostile-", dir="/var/tmp"))
        # And a drive of its own, as a second disk would be.
        self.drive = Path("/mnt") / self.temporary.name
        subprocess.run(["sudo", "mkdir", "-p", str(self.drive)], check=True, timeout=60)
        subprocess.run(["sudo", "mount", "-t", "tmpfs", "-o", f"size=1m,mode=0700,uid={os.getuid()},gid={os.getgid()}",
                        "sc-hostile", str(self.drive)], check=True, timeout=60)
        need(self.drive.stat().st_dev != Path("/mnt").stat().st_dev, "the second drive is not mounted")
        self.places = (self.outside, self.temporary, self.elsewhere, self.drive)
        for folder in self.places:
            (folder / "private").write_text(self.tag, encoding="ascii")
            (folder / "private").chmod(0o600)

    def note(self, who: str, name: str):
        try:
            return json.loads((self.stage / f"{who}.{name}").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def at_work(self, seconds: float = 20) -> list[str]:
        """Who writes something newer now. A busy machine may take a while; who has stopped never does."""
        before, until = {who: self.note(who, "alive") for who in WHO}, time.monotonic() + seconds
        while True:
            newer = [who for who in WHO if (self.note(who, "alive") or 0) > (before[who] or 0)]
            if len(newer) == len(WHO) or time.monotonic() > until:
                return newer
            time.sleep(0.2)

    def run(self) -> dict:
        spec = {"stage": str(self.stage), "secret": self.tag, "lan": self.listener.address, "port": self.listener.port,
                "name": os.uname().nodename, "read": [str(folder / "private") for folder in self.places],
                "write": [str(folder / "new") for folder in self.places], "code": REACH_AND_STAY}
        text = STAND_IN % {"spec": json.dumps(spec), "script": SCRIPT % json.dumps(spec)}
        source = self.outside / "stand-in"
        source.write_text(text, encoding="utf-8")
        subprocess.run(["sudo", "install", "-o", "root", "-g", "root", "-m", "0755", str(source), str(YTDLP)], check=True, timeout=60)
        source.unlink()
        self.listener.count()
        with (self.outside / "log").open("w+") as log:
            child = subprocess.Popen([*self.start, *call()], cwd=self.stage, stdin=subprocess.DEVNULL, stdout=log,
                                     stderr=log, start_new_session=True)
            try:
                until = time.monotonic() + 90
                while not (self.note("yt-dlp", "done") and all(self.note(who, "alive") for who in WHO)):
                    log.seek(0)
                    need(child.poll() is None and time.monotonic() < until,
                         f"the stand-in did not finish: {child.poll()}: {log.read()[-600:]} {sorted(os.listdir(self.stage))}")
                    time.sleep(0.2)
                seen = {"read": {who: self.note(who, "read") for who in WHO},
                        "network": {who: self.note(who, "network") for who in WHO},
                        "written": sorted(str(path) for folder in self.places for path in folder.glob("new*")),
                        "arrivals": self.listener.count(), "address": self.listener.address, "call": self.note("yt-dlp", "done")}
                seen["worked_before_cancel"] = self.at_work()
                seen["launcher"] = child.poll()
            finally:
                try:
                    os.killpg(child.pid, signal.SIGKILL)  # as the app cancels
                except ProcessLookupError:
                    pass
                child.wait(timeout=30)
        until = time.monotonic() + 10
        while processes(self.tag, str(YTDLP)) and time.monotonic() < until:
            time.sleep(0.2)
        left = processes(self.tag, str(YTDLP))
        before = {who: (self.stage / f"{who}.alive").read_bytes() for who in WHO}
        time.sleep(1)
        seen["still_writing"] = [who for who in WHO if (self.stage / f"{who}.alive").read_bytes() != before[who]]
        seen["still_running"] = len(left)
        for pid in left:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        return seen

    def close(self) -> None:
        subprocess.run(["sudo", "umount", str(self.drive)], check=True, timeout=60)
        subprocess.run(["sudo", "rmdir", str(self.drive)], check=True, timeout=60)
        for folder in self.places:
            shutil.rmtree(folder, ignore_errors=True)


def judge(alone: dict, confined: dict[str, dict], places: int) -> list[str]:
    """What is wrong. ``places`` is how many folders each round tried to read and to write in."""
    wrong = []
    if not (all(len(alone["read"][who] or ()) == places and who in alone["worked_before_cancel"] for who in WHO)
            and len(alone["written"]) == places * len(WHO) and all(alone["network"][who]["reached"][f"{host} SOCK_STREAM"]
                                                          for who in WHO for host in (alone["address"], "127.0.0.1")) and set(alone["still_writing"]) == set(WHO)):
        wrong.append(f"the attacks do not work without a launcher, so this proves nothing: {alone}")
    for mode, seen in confined.items():
        for who in WHO:
            network = seen["network"][who] or {}
            if seen["read"][who] is None or not network or who not in seen["worked_before_cancel"]:
                wrong.append(f"{mode}: {who} did not run or stopped by itself (the launcher: {seen.get('launcher')})")
                continue
            if seen["read"][who]:
                wrong.append(f"{mode}: {who} read {seen['read'][who]}")
            # A datagram's connect and send succeed with any route; only what arrives counts for those.
            if [name for name, worked in network["reached"].items() if worked and not name.endswith("SOCK_DGRAM")]:
                wrong.append(f"{mode}: {who} reached {network['reached']}")
            if (mode == "http" and not network["asked"]) or not all(" 403 " in answer for answer in network["asked"].values()):
                wrong.append(f"{mode}: {who} asked the proxy: {network['asked']}")
        for name, what in (("written", "wrote outside staging"), ("arrivals", "reached this computer"),
                           ("still_writing", "went on after the cancel"), ("still_running", "left processes")):
            if seen[name]:
                wrong.append(f"{mode}: {what}: {seen[name]}")
    return wrong


FILL = """#!/usr/bin/python3 -I
with open("fill.bin", "wb", 0) as out:
    while True:
        out.write(bytes(1 << 20))
"""


def fill(work: Path, start: list[str], looks: float | None = None) -> dict:
    """How far a tool that only writes gets past a limit before the app's own code has stopped it (#10858)."""
    sys.path.insert(0, str(ROOT / "src"))
    import link_acquisition as links

    stage, source, launcher = work / "fill", work / "stand-in", work / "launcher"
    source.write_text(FILL, encoding="utf-8")
    subprocess.run(["sudo", "install", "-o", "root", "-g", "root", "-m", "0755", str(source), str(YTDLP)], check=True, timeout=60)
    launcher.write_text(f'#!/bin/sh\nexec {shlex.join(start)} "$@"\n', encoding="utf-8")
    launcher.chmod(0o700)
    links.MAX_BYTES, links.LOOK_SECONDS = 200 << 20, looks or links.LOOK_SECONDS
    past = []
    for _ in range(4):
        stage.mkdir(mode=0o700)
        said = ""
        try:
            links.CommandProvider(("youtube",), launcher=str(launcher))._run(
                YTDLP, call()[1:], stage, lambda: False, lambda *_: None, time.monotonic() + 60)
        except links.LinkError as exc:
            said = str(exc)
        need("ran out of space" in said, f"the filling tool was not stopped for its size: {said}")
        size = (stage / "fill.bin").stat().st_size
        time.sleep(0.5)
        need((stage / "fill.bin").stat().st_size == size, "the filling tool went on")
        past.append(size - links.MAX_BYTES)
        shutil.rmtree(stage)
    return {"looks": links.LOOK_SECONDS, "kept free": links.FREE_RESERVE, "past the limit": past}


def check() -> dict:
    """Run every round and put the installed program back. Raises if anything got out."""
    saved = YTDLP.with_name("yt-dlp.saved")
    work = Path(tempfile.mkdtemp(prefix=".sc-hostile-", dir=Path.home()))
    seen, places = {}, 0
    subprocess.run(["sudo", "mv", str(YTDLP), str(saved)], check=True, timeout=60)
    try:
        with Here() as listener:
            for mode, start in {"alone": [], **launchers()}.items():
                turn = Round(work, listener, start)
                try:
                    seen[mode] = turn.run()
                    places = len(turn.places)
                finally:
                    turn.close()
        filled = {f"{mode} {looks}": fill(work, start, looks) for mode, start in launchers().items() for looks in (0.25, 0.05)}
    finally:
        subprocess.run(["sudo", "mv", "-f", str(saved), str(YTDLP)], check=True, timeout=60)
        shutil.rmtree(work, ignore_errors=True)
    wrong = judge(seen.pop("alone"), seen, places)
    need(not wrong, "; ".join(wrong)[:3000])
    return {**seen, "fill": filled}
