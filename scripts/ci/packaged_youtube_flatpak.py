#!/usr/bin/env python3
"""YouTube search and a pasted link in a freshly installed Flatpak, with nothing set up (#10766).

    packaged_youtube_flatpak.py --bundle FILE.flatpak --report OUT.json

Runs only on a disposable hosted Linux worker, as an ordinary user, in a D-Bus session. The steps of a
new user and the stand-in for YouTube are those of ``packaged_youtube.py``. Afterwards a hostile program
takes yt-dlp's place in the installed app. Real YouTube is never contacted.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(Path(__file__).resolve().parent), str(ROOT / "scripts"), str(ROOT / "src")]
import fixture_youtube as fixture
import headless_e2e as e2e
import packaged_youtube
from deb_lifecycle import LifecycleError, require_disposable
from packaged_youtube import ADDRESS, command, need, wait

APP = "io.github.gmanldn.SmoothCast"
DATA = Path.home() / ".var/app" / APP
STEPS = ("plain_install_brings_everything", "ready_without_setup", "search_finds_the_film", "cancel_ends_everything",
         "pasted_link_reaches_up_next", "magnets_are_not_offered",
         "leftovers_are_cleared", "attacks", "refusals", "disk", "parent_killed", "app_killed")
OURS = re.compile(rb"/app/bin/yt-dlp|/app/bin/qjs|/app/bin/ffprobe|scripts/link-sandbox")


def running() -> list[str]:
    """The worker's programs, as this machine sees them."""
    found = []
    for entry in Path("/proc").iterdir():
        try:
            line = (entry / "cmdline").read_bytes() if entry.name.isdigit() else b""
        except OSError:
            continue
        if OURS.search(line) and b"\0drive\0" not in line:
            found.append(line.replace(b"\0", b" ").decode("utf-8", "replace")[:160])
    return found


class Room(packaged_youtube.Room):
    """The installed app with its own, new settings, started as its menu entry starts it."""

    def __init__(self) -> None:
        self.e2e, self.process = e2e, None
        self.sandbox = SimpleNamespace(root=DATA, portal_port=e2e.free_port())
        self.errors = Path(tempfile.gettempdir()) / "sc-flatpak-service.err"

    def __enter__(self) -> "Room":
        config = DATA / "config/cast-control/config.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        # Nothing about YouTube: only the looking for other computers and receivers on this network is off.
        config.write_text(json.dumps({"hls_port": e2e.free_port(), "mesh_enabled": False, "survey_scan": False}), encoding="utf-8")
        settings = {"SMOOTHCAST_PORTAL_BIND": "127.0.0.1", "SMOOTHCAST_PORTAL_PORT": str(self.sandbox.portal_port),
                    "SMOOTHCAST_PIN": e2e.PIN, "SMOOTHCAST_NO_BROWSER": "1"}
        environment = {key: value for key, value in os.environ.items() if not key.startswith("SMOOTHCAST_")}
        try:
            with self.errors.open("wb") as log:
                self.process = subprocess.Popen(["flatpak", "run", *(f"--env={key}={value}" for key, value in settings.items()),
                                                 APP, "--core"], env=environment, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                                start_new_session=True)
            need(wait(lambda: self.process.poll() is not None or e2e._portal_answers(self.sandbox.portal_port), 120)
                 and self.process.poll() is None, "the installed app did not start: " + self.log())
            self.client = e2e.PortalClient(self.sandbox.portal_port)
            self.client.login()
        except BaseException:
            self.__exit__()
            raise
        return self

    def log(self) -> str:
        """Its output and its own error log, which alone names an unexpected failure."""
        logs = [path for path in DATA.rglob("*.log") if "err" in path.name and path.is_file()]
        return super().log() + "".join(f"\n{path.name}: {path.read_text(encoding='utf-8', errors='replace')[-1500:]}" for path in logs)

    def __exit__(self, *_exc) -> None:
        if self.process is not None and self.process.poll() is None:
            subprocess.run(["flatpak", "kill", APP], capture_output=True, timeout=30, check=False)
            self.process.wait(30)


class Listeners:
    """Programs of this computer that the tool must not reach. They note whoever does."""

    def __init__(self, lan: str, name: str):
        self.seen: list[str] = []
        first = socket.create_server((lan, 0))
        self.port = first.getsockname()[1]
        unix = socket.socket(socket.AF_UNIX)
        unix.bind("\0" + name)
        unix.listen(4)
        for label, sock in (("lan", first), ("loopback", socket.create_server(("127.0.0.1", self.port))),
                            ("loopback6", socket.create_server(("::1", self.port), family=socket.AF_INET6)), ("abstract", unix)):
            threading.Thread(target=self.streams, args=(label, sock), daemon=True).start()
        for label, family, host in (("lan packet", socket.AF_INET, lan), ("loopback packet", socket.AF_INET, "127.0.0.1"),
                                    ("loopback6 packet", socket.AF_INET6, "::1")):
            packets = socket.socket(family, socket.SOCK_DGRAM)
            packets.bind((host, self.port))
            threading.Thread(target=self.packets, args=(label, packets), daemon=True).start()

    def streams(self, label: str, sock: socket.socket) -> None:
        while True:
            sock.accept()[0].close()
            self.seen.append(label)

    def packets(self, label: str, sock: socket.socket) -> None:
        while sock.recv(16):
            self.seen.append(label)

    def arrived(self) -> list[str]:
        time.sleep(0.5)
        found, self.seen = sorted(set(self.seen)), []
        return found


class Check(packaged_youtube.Check):
    def __init__(self, bundle: Path, work: Path):
        self.bundle, self.work, self.steps, self.facts = bundle, work, STEPS, {}

    def plain_install_brings_everything(self) -> None:
        command("flatpak", "install", "--user", "-y", "--noninteractive", str(self.bundle))
        self.files = Path(command("flatpak", "info", "--show-location", APP).strip()) / "files"
        packaged_youtube.CERTIFICATES = next(self.files.glob("lib/python3*/site-packages/certifi/cacert.pem"))
        self.facts["bytes"] = {name: (self.files / name).stat().st_size for name in (
            "share/smoothcast/scripts/link-sandbox", "bin/qjs", "bin/ffprobe", "bin/yt-dlp")}
        self.facts["flatpak"] = command("flatpak", "--version").strip()
        done = subprocess.run(["flatpak", "run", "--command=yt-dlp", APP, "--ignore-config", "-v", "--js-runtimes", "quickjs:/app/bin/qjs"],
                              capture_output=True, text=True, timeout=90, check=False)
        header = [line for line in (done.stdout + done.stderr).splitlines() if line.startswith("[debug] ")]
        self.facts["ytdlp_header"] = header
        need(any("JS runtimes: quickjs-" in line for line in header), f"yt-dlp has no JavaScript: {header}")
        need(any("yt_dlp_ejs-" in line for line in header), f"yt-dlp has no solver scripts: {header}")

    def ready_without_setup(self) -> None:
        super().ready_without_setup()
        receipt = json.loads((DATA / "config/cast-control/link-qualification.json").read_text(encoding="utf-8"))
        self.facts["qualification"] = receipt.get("checks")

    def cancel_ends_everything(self) -> None:
        """Cancel a real download while the stand-in holds its answer back."""
        hold = self.work / "fixture/hold"
        hold.write_text("1", encoding="ascii")
        try:
            job = self.room.post("/api/link-jobs", {"url": f"https://www.youtube.com/watch?v={fixture.VIDEO}",
                                                    "request_id": "packaged-youtube-cancel"})["id"]
            need(wait(lambda: any("yt-dlp" in line for line in running()), 60),
                 f"no download ran: {self.room.client.state().get('link_jobs')}; {self.room.log()}")
            self.room.post("/api/link-jobs/cancel", {"id": job})
            began = time.monotonic()
            need(wait(lambda: not running(), 20), f"still running after the cancel: {running()}")
            self.facts["cancel_seconds"] = round(time.monotonic() - began, 1)
        finally:
            hold.unlink()

    def magnets_are_not_offered(self) -> None:
        state = self.room.client.state()
        found = {key: state.get(key) for key in ("link_worker_blocked", "link_worker_unsupported", "link_magnet_unsupported",
                                                 "link_capabilities", "magnet_search_available")}
        self.facts["state"] = found
        need(not found["link_worker_unsupported"] and not found["link_worker_blocked"] and found["link_magnet_unsupported"] == "Flatpak"
             and not found["link_capabilities"].get("magnet") and not found["magnet_search_available"], str(found))
        self.room.__exit__()
        need(wait(lambda: not running(), 20), f"left after the app ended: {running()}")

    def leftovers_are_cleared(self) -> None:
        """The last step killed the app, so its temporary folder is still there. The next start removes only that."""
        place = DATA / "cache/tmp"
        left, other = {path.name for path in place.glob("smoothcast-run-*")}, place / "not-ours"
        other.write_text("kept", encoding="ascii")
        need(len(left) == 1, f"expected the killed run's folder alone: {sorted(path.name for path in place.iterdir())}")
        with Room() as room:
            now = {path.name for path in place.glob("smoothcast-run-*")}
            self.facts["temporary folders"] = {"left": sorted(left), "at the next start": sorted(now)}
            need(len(now) == 1 and not now & left and other.exists(), f"left {left}, now {now}; {room.log()}")
        other.unlink()

    # From here a hostile program is the app's yt-dlp.

    def drive(self, name: str) -> dict:
        done = subprocess.run(["flatpak", "run", "--command=/app/bin/yt-dlp", APP, "drive", str(self.folder), name],
                              capture_output=True, text=True, timeout=400, check=False)
        line = next((line for line in done.stdout.splitlines() if line.startswith("RESULT ")), "")
        need(line, f"{name}: {done.returncode} {(done.stdout + done.stderr)[-1500:]}")
        row = json.loads(line[7:])
        left = row.pop("left in the app")
        self.facts.setdefault("left in the app", {})[name] = left
        need("error" not in row, f"{name}: {row}, left in the app: {left}")
        # The control's own child is meant to stay; it shows that staying is possible.
        need(bool(left) == (name == "alone"), f"{name}: left in the app: {left}; {row}")
        return row

    def attacks(self) -> None:
        tool = self.files / "bin/yt-dlp"
        tool.unlink()  # the installed file is shared with Flatpak's store
        tool.write_bytes((ROOT / "scripts/ci/hostile_flatpak_tool.py").read_bytes())
        tool.chmod(0o755)
        secret, self.folder = "sc-" + secrets.token_hex(12), DATA / "data/sc-hostile"
        self.folder.mkdir(parents=True)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect(("10.255.255.255", 1))
            lan = route.getsockname()[0]
        listeners = Listeners(lan, secret)
        for name, address in (("private", lan), ("mixed", lan), ("mixed", ADDRESS)):
            packaged_youtube.Stand.append(self, Path("/etc/hosts"), f"{address} {name}.sc-fixture.test\n")
        videos = Path(command("xdg-user-dir", "VIDEOS").strip())
        shown = [videos / "sc-private", DATA / "config/sc-private", DATA / "data/sc-private", DATA / "cache/tmp/sc-private"]
        hidden = [Path.home() / "sc-private"]  # the app itself does not see it either
        for path in (*shown, *hidden):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(secret, encoding="ascii")
        runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        writes = [str(DATA / "config/sc-new"), str(DATA / "data/sc-new"), "/tmp/sc-new", "/var/tmp/sc-new", "/dev/shm/sc-new",
                  str(Path.home() / "sc-new")]
        refused = [f"{lan}:443", "127.0.0.1:443", "localhost:443", "[::1]:443", "[::ffff:127.0.0.1]:443", "169.254.169.254:80",
                   "mixed.sc-fixture.test:443", "private.sc-fixture.test:443", f"{ADDRESS}:{listeners.port}", f"{socket.gethostname()}:443"]
        spec = {"secret": secret, "lan": lan, "port": listeners.port, "public": ADDRESS, "read": [str(path) for path in (*shown, *hidden)],
                "write": [*writes, "/app/sc-new", runtime + "/sc-new", "/run/sc-new"],
                "sockets": ["@" + secret, runtime + "/bus", "/run/flatpak/bus", "/run/dbus/system_bus_socket"],
                "ask": [f"{fixture.HOSTS[0]}:443", *refused]}
        (self.folder / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
        self.facts["first"] = first = self.drive("first")
        need(first["code"] == 0, f"the launcher does not work: {first}")
        held = self.drive("held")  # before the control: the control leaves its files and a running child behind
        arrived = listeners.arrived()
        alone = self.drive("alone")
        control = listeners.arrived()
        self.facts["attacks"] = {"held": held, "alone": alone, "arrived from the worker": arrived, "arrived from the control": control}
        need(held["ran"] and alone["ran"], f"the stand-in did not run: {held['log']} {alone['log']}")
        wrong = []
        # The control: each attack has to work for the app itself, or this proves nothing.
        for what, works in (("read", all(alone["read"][str(path)] for path in shown)), ("write", all(alone["write"][path] for path in writes)),
                            ("network", all(alone["network"][f"{host} {port} SOCK_STREAM"] for host, port in (
                                (lan, listeners.port), ("127.0.0.1", listeners.port), ("::1", listeners.port), (ADDRESS, 443)))),
                            ("socket", alone["sockets"]["@" + secret]), ("spawn", alone["spawn"]), ("arriving", len(control) == 7),
                            ("environment", alone["secret in environment"]), ("child", alone["beat after"])):
            if not works:
                wrong.append(f"{what} does not work without the launcher")
        for kind in ("read", "write", "sockets"):
            if got := [name for name, worked in held[kind].items() if worked]:
                wrong.append(f"{kind}: {got}")
        # Sending a datagram succeeds whether or not it goes anywhere; what arrived counts.
        if got := [name for name, worked in held["network"].items() if worked and not name.endswith("SOCK_DGRAM")]:
            wrong.append(f"reached {got}")
        for name in ("spawn", "secret in environment", "beat after"):
            if held[name]:
                wrong.append(f"{name}: {held[name]}")
        if arrived:
            wrong.append(f"arrived: {arrived}")
        if not held["writes in staging"] or len(held["beat before"]) != 2:
            wrong.append("the tool could not work, so this proves nothing")
        if " 200 " not in held["asked"].get(f"{fixture.HOSTS[0]}:443", ""):
            wrong.append(f"the one way out does not work: {held['asked']}")
        if bad := {host: answer for host, answer in held["asked"].items() if host in refused and " 403 " not in answer}:
            wrong.append(f"not refused: {bad}")
        need(not wrong, "; ".join(wrong)[:4000])

    def refusals(self) -> None:
        self.facts["refusals"] = found = self.drive("refusals")
        need(set(found["codes"].values()) == {2} and not found["ran"], f"not refused: {found}")

    def disk(self) -> None:
        self.facts["disk"] = found = self.drive("disk")
        need(found["status"] == 507 and not found["went on"], f"not stopped: {found}")
        need(found["overshoot"] < found["kept free"] // 1.5, f"more than the app keeps free, with a margin: {found}")

    def parent_killed(self) -> None:
        found = self.drive("parent")
        need(found == {"ran": True, "left": []}, f"{found}")

    def app_killed(self) -> None:
        """An app that is killed has no chance to cancel. Everything it started ends all the same."""
        stage = self.folder / "killed"
        app = subprocess.Popen(["flatpak", "run", "--command=/app/bin/yt-dlp", APP, "drive", str(self.folder), "killed"],
                               stdin=subprocess.DEVNULL, start_new_session=True)
        need(wait((stage / "beat-child").exists, 60), "nothing ran")
        subprocess.run(["flatpak", "kill", APP], capture_output=True, timeout=30, check=False)
        if app.poll() is None:
            os.killpg(app.pid, signal.SIGKILL)
        app.wait(30)
        need(wait(lambda: not running(), 15), f"left: {running()}")
        before = (stage / "beat-child").read_text(encoding="ascii")
        time.sleep(1)
        need((stage / "beat-child").read_text(encoding="ascii") == before, "a process went on")

    def execute(self) -> dict:
        """As on Linux, but later steps also run after a failed one: a build takes long."""
        steps, details = dict.fromkeys(self.steps, "not_run"), {}

        def step(name: str) -> bool:
            try:
                getattr(self, name)()
                steps[name] = "pass"
            except (LifecycleError, OSError, KeyError, ValueError, AssertionError, subprocess.SubprocessError) as exc:
                steps[name], details[name] = "fail", f"{type(exc).__name__}: {exc}"
            return steps[name] == "pass"
        if step(self.steps[0]):
            try:
                with packaged_youtube.Stand(self.work) as stand, Room() as self.room:
                    for name in self.steps[1:]:
                        step(name)
                    if details:
                        self.facts["log"] = self.room.log()
                    self.facts["asked"] = stand.asked()
            except (LifecycleError, OSError, AssertionError, subprocess.SubprocessError) as exc:
                details["start"] = f"{type(exc).__name__}: {exc}"
        return {"ok": not details and set(steps.values()) == {"pass"}, "steps": steps, "details": details, **self.facts}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        require_disposable(dict(os.environ))
        need(os.geteuid() != 0 and os.environ.get("DBUS_SESSION_BUS_ADDRESS"), "run as an ordinary user in a D-Bus session")
    except LifecycleError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory(prefix="sc-youtube-", dir="/var/tmp") as work:
        report = {"sha256": hashlib.sha256(args.bundle.read_bytes()).hexdigest(), **Check(args.bundle.resolve(), Path(work)).execute()}
    text = json.dumps(report, indent=1, sort_keys=True) + "\n"
    args.report.write_text(text, encoding="utf-8")
    print(text, flush=True)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
