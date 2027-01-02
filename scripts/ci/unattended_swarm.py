#!/usr/bin/env python3
"""Magnet downloads that nobody set up: install or update, wait, download, restart, download (#10789).

    unattended_swarm.py --base FOLDER --commit SHA --report OUT.json     (the source install)

``installed_package`` is the same proof for a .deb; ``deb_link_worker.py`` calls it. The app runs as it
does for a person, outside its test mode, so it sets itself up. Nothing here runs ``--link-check``,
presses a button or changes a setting, except the automatic updates of the source install.

The source case installs an older build with its own setup, takes the three programs away that older
installs lack, and lets that build's own updater fetch COMMIT from GitHub. Only the answer to "which
commit is newest" is ours. Run it on a disposable Debian 13 as an ordinary user with sudo.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "scripts"), str(ROOT / "setup"), str(Path(__file__).resolve().parent)]
from controlled_swarm import App, Swarm, command, make_film, need
import local_api_transport
from deb_lifecycle import LifecycleError, require_disposable

READY = 420.0
PIECE = 2.0  # streamer.HLS_SEGMENT_SECONDS: the stand-in TV plays in real time
GONE = ("aria2", "slirp4netns", "bubblewrap")
NAMES = ("aria2c", "slirp4netns", "bwrap")


def step(text: str) -> None:
    print(time.strftime("%H:%M:%S ") + text, flush=True)


class Unattended(App):
    """The app as a person has it: not in test mode, and without a word about downloads."""

    def __init__(self, app: str, swarm: Swarm):
        super().__init__(app, swarm)
        self.env.pop("SMOOTHCAST_TEST_CONTEXT")
        self.use_our_tracker()
        self.receipts: list[dict] = []
        self.shown: list[dict] = []  # what the host could read, in order

    def ready(self, seconds: float = READY) -> float:
        """Wait until the room itself offers magnet downloads. YouTube must be there too."""
        began = time.monotonic()
        while True:
            state = self.room.state()
            shown = {"setup": state.get("link_magnet_setup"), "settings_say": self.why()}
            if not self.shown or any(self.shown[-1][key] != value for key, value in shown.items()):
                self.shown.append({"after_seconds": round(time.monotonic() - began, 1), **shown})
            offered = state.get("link_capabilities") or {}
            if offered.get("magnet") is True and offered.get("youtube") is True:
                return round(time.monotonic() - began, 1)
            need(time.monotonic() - began < seconds, "downloads did not turn on: " + json.dumps(
                {"offered": offered, "setup": state.get("link_magnet_setup"), "why": self.why(),
                 "lacks": state.get("link_local_prerequisites"), "log": self.log()}))
            time.sleep(2)

    def why(self) -> str:
        """The sentence the host reads in Settings."""
        _status, reply, _ = self.room.request("GET", "/api/update")
        return str((reply.get("link_setup") or {}).get("message", ""))

    def log(self) -> str:
        found = [self.errors, *self.sandbox.root.rglob("core.log"), *self.sandbox.root.rglob("errors.log"), *self.sandbox.root.rglob("smoothcast*.log")]
        return "\n".join(path.read_text(encoding="utf-8", errors="replace")[-1500:] for path in found if path.is_file())

    def download(self, when: str) -> None:
        waited, before = self.ready(), self.swarm.sent()
        number = len(self.receipts) + 1
        receipt = {"when": when, "ready_after_seconds": waited,
                   **self.finish(self.add(f"unattended-{number}"), before, queued=number)}
        self.receipts.append(receipt)
        need(receipt["queue_ready"] and receipt["actual_sha256"] == receipt["expected_sha256"]
             and receipt["peer_payload_bytes"] >= receipt["film_bytes"]
             and self.swarm.seen()["denied_peer_connections"] == 0, f"{when}: {json.dumps(receipt)}")

    def stop(self) -> None:
        import headless_e2e as e2e
        if self.process is not None:
            e2e.stop_process(self.process)
            self.process = None


def films(work: Path) -> list[Path]:
    found = []
    for number, tone in enumerate((440, 660), 1):
        (work / f"seed{number}").mkdir(parents=True)
        found.append(make_film(work / f"seed{number}" / f"unattended-film-{number}.mkv", tone))
    return found


def make_long_film(path: Path) -> Path:
    """Longer than the service needs to look again."""
    command("ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-n", "-f", "lavfi", "-i",
            "testsrc2=size=320x180:rate=10:duration=1200", "-f", "lavfi", "-i", "sine=frequency=330:duration=1200",
            "-c:v", "libx264", "-preset", "ultrafast", "-g", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path),
            timeout=600)
    return path


def installed_package(app: str, work: Path) -> dict:
    folder = work / "unattended"
    try:
        first, second = films(folder)
        with Swarm(folder, first) as swarm, Unattended(app, swarm) as host:
            host.start()
            host.download("after the install")
            host.stop()
            swarm.__exit__()
            with Swarm(folder, second) as host.swarm:
                host.start()
                host.download("after a restart")
            return {"downloads": host.receipts}
    finally:
        shutil.rmtree(folder, ignore_errors=True)


class Cast:
    """A film on a stand-in TV, which plays it piece by piece in real time. Needs PyChromecast and zeroconf."""

    def __init__(self, host: "Source", film: Path):
        self.host, self.film = host, film
        self.tv = host.tv
        self.tv.follow_live, self.tv.fetch_timeout = True, 10.0
        self.tv.slow_segments(PIECE)

    def __enter__(self) -> "Cast":
        self.calls, self.errors = len(self.tv.calls), len(self.tv.media_fetch_errors)
        self.pieces = len(self.tv.segments_played)
        reply = local_api_transport.request(self.host.sandbox.socket_path, "play", {"media": str(self.film)})
        need(reply.get("ok") and reply["result"].get("accepted"), f"the film was refused: {reply}")
        deadline = time.monotonic() + 120
        while len(self.tv.segments_played) < self.pieces + 2:
            need(time.monotonic() < deadline, f"the film did not start: {self.host.log()}")
            time.sleep(0.5)
        return self

    def undisturbed(self) -> dict:
        """One start, no stop, no failed piece, and never a longer wait than the pieces themselves need."""
        times = [moment for moment, _position in self.tv.segments_played[self.pieces:]]
        sent = [data.get("type") for _, data in self.tv.calls[self.calls:]]
        found = {"seconds": round(times[-1] - times[0]), "pieces": len(times), "starts": sent.count("LOAD"),
                 "stops": sent.count("STOP"), "failed_pieces": len(self.tv.media_fetch_errors) - self.errors,
                 "longest_wait": round(max(b - a for a, b in zip(times, [*times[1:], time.monotonic()])), 1)}
        need(found["starts"] == 1 and not found["stops"] and not found["failed_pieces"]
             and found["longest_wait"] < PIECE + 3, f"the film was disturbed: {found}")
        return found

    def __exit__(self, *_exc) -> None:
        self.host.room.action("stop")


class Source(Unattended):
    """A source install in a profile of its own. It runs as its service does, and updates itself."""

    def __init__(self, work: Path, swarm: Swarm, oldest: str, commit: str):
        self.installed = work / "opt" / "smoothcast"
        super().__init__(str(self.installed / "sc.py"), swarm)
        self.commit = commit
        config = self.sandbox.root / "config" / self.folder / "config.json"
        config.write_text(json.dumps({**json.loads(config.read_text(encoding="utf-8")),
                                      "auto_update_installed": True}), encoding="utf-8")
        # The one thing that is ours: a repository in which develop moves when the proof says so. The updater
        # ignores Git's own settings, so a stand-in for git answers for that address. All the rest is real.
        official, self.develop = "https://github.com/gmanldn/smoothcast.git", work / "develop.git"
        self.run("/usr/bin/git", "clone", "-q", "--bare", "--no-tags", str(ROOT), str(self.develop))
        self.publish(oldest)
        shim = work / "bin" / "git"
        shim.parent.mkdir(parents=True)
        shim.write_text(f'#!/bin/sh\nexec /usr/bin/git -c url.file://{self.develop}.insteadOf={official} "$@"\n', encoding="utf-8")
        shim.chmod(0o755)
        # What smoothcast-core.service sets.
        self.env.update(PATH=f"{shim.parent}:{self.env['PATH']}", PYTHONPATH="setup:src", SMOOTHCAST_LAUNCH="daemon",
                        SMOOTHCAST_NO_BROWSER="1", SMOOTHCAST_BOOT_FOREGROUND="1")
        from fakecast.receiver import FakeCastReceiver
        self.tv = FakeCastReceiver(port=0).start()
        self.env["SMOOTHCAST_RECEIVER"] = f"127.0.0.1:{self.tv.port}"
        self.stopping = threading.Event()
        self.service: threading.Thread | None = None

    def run(self, *args: str, timeout: float = 1200) -> str:
        done = subprocess.run(args, env=self.env, cwd=self.sandbox.root, capture_output=True, text=True,
                              timeout=timeout, check=False, stdin=subprocess.DEVNULL)
        need(not done.returncode, f"{' '.join(args[:3])}: {(done.stdout + done.stderr)[-1500:]}")
        return done.stdout + done.stderr

    def publish(self, commit: str) -> None:
        self.run("/usr/bin/git", "-C", str(self.develop), "update-ref", "refs/heads/develop", commit)

    def install(self, base: Path) -> None:
        self.run("/usr/bin/python3", str(base / "setup" / "bootstrap.py"), "--target", "linux", "--yes",
                 "--no-shortcuts", "--install-dir", str(self.installed), timeout=1800)
        import boot_service  # what its --enable leaves behind, apart from the calls to systemd
        import install_location
        (self.installed / install_location.BOOT_SERVICE_MARKER).write_bytes(boot_service.MARKER)

    @staticmethod
    def daemons() -> list[int]:
        found = subprocess.run(["pgrep", "-u", str(os.getuid()), "-f", "sc_core_daemon.py"],
                               capture_output=True, text=True, check=False).stdout
        return [int(pid) for pid in found.split()]

    def build(self) -> str:
        """The commit of the program that runs now."""
        for pid in self.daemons():
            for part in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0"):
                if part.endswith(b"sc_core_daemon.py"):
                    marker = Path(os.fsdecode(part)).parent / ".smoothcast-build"
                    named = re.findall(r"[0-9a-f]{40}", os.fsdecode(part))  # an updated build lies in a folder of that name
                    return named[-1] if named else marker.read_text(encoding="ascii").split()[0]
        return ""

    def start(self) -> None:
        self.stopping.clear()
        self.service = threading.Thread(target=self.serve, daemon=True)
        self.service.start()
        self.enter()

    def serve(self) -> None:
        """This container has no systemd: the unit's own command, started again when the unit would be."""
        while not self.stopping.is_set():
            with self.errors.open("ab") as log:
                self.process = subprocess.Popen(
                    ["/usr/bin/python3", "-u", str(self.installed / "setup" / "boot_service.py"), "--run"],
                    cwd=self.installed, env=self.env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
            if self.process.wait() in (0, 3):
                return
            self.stopping.wait(2)

    def enter(self, seconds: float = 180) -> None:
        import headless_e2e as e2e
        deadline = time.monotonic() + seconds
        while True:
            try:
                self.room = e2e.PortalClient(self.sandbox.portal_port)
                self.room.login()
                return
            except (OSError, AssertionError) as exc:
                need(time.monotonic() < deadline, f"the service does not answer ({exc}): {self.log()}")
                time.sleep(1)

    def stop(self) -> None:
        self.stopping.set()
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(60)
            except subprocess.TimeoutExpired:
                self.process.kill()
        if self.service is not None:
            self.service.join(10)
        for number in (signal.SIGTERM, signal.SIGKILL):
            for pid in self.daemons():
                try:
                    os.kill(pid, number)
                except ProcessLookupError:
                    pass
            deadline = time.monotonic() + 20
            while self.daemons() and time.monotonic() < deadline:
                time.sleep(0.2)
        need(not self.daemons(), "the service did not stop")

    def __exit__(self, *exc) -> None:
        try:
            self.stop()
        finally:
            self.tv.stop()
            super().__exit__(*exc)

    def update(self) -> float:
        """A new commit is on develop. Nobody runs the updater: the service finds it, prepares it and starts again."""
        self.publish(self.commit)
        began, said = time.monotonic(), ""
        while self.build() != self.commit:
            if (now := self.updates()) != said and now:
                said = now
                step("  the service says: " + said)
            need(time.monotonic() - began < 1500, f"the update did not arrive, running {self.build()}: {said} {self.log()}")
            time.sleep(20)
        self.enter()
        return round(time.monotonic() - began, 1)

    def become_managed(self, older: str) -> None:
        """A first update, taken at the next start of the service. From then on it runs from releases/, as on a
        computer that has been updated before. A new installation does not start itself again for an update."""
        self.publish(older)
        deadline = time.monotonic() + 600
        while '"deferred"' not in (said := self.updates()):
            need(time.monotonic() < deadline, f"the first update was not staged: {said} {self.log()}")
            time.sleep(10)
        self.stop()
        self.start()
        need(self.build() == older, f"the older build is {older}, running {self.build()}: {said} {self.log()}")

    def updates(self) -> str:
        """What the service says about the waiting update, or nothing while it starts again."""
        try:
            _status, reply, _ = self.room.request("GET", "/api/update")
        except (OSError, http.client.HTTPException, ValueError):
            return ""
        return json.dumps({key: reply.get(key) for key in (
            "state", "message", "bounce_blocked", "prepare_blocked", "casting", "discovery_failed")})

    def copies(self) -> dict[str, tuple]:
        """Our own programs in this profile: the place, and facts that change when one is fetched again."""
        found = {}
        for path in (self.sandbox.root / "data").rglob("link-tools/*/*"):
            info = path.stat()
            need(info.st_mode & 0o777 == 0o500, f"{path.name} has mode {info.st_mode:o}")
            found[path.name] = (str(path), info.st_ino, info.st_mtime_ns)
        return found


def source_install(base: Path, commit: str, work: Path) -> dict:
    """Every step is needed for the next, so the first failure ends it."""
    first, second = films(work)
    long_film = make_long_film(work / "long-film.mkv")
    seeder = work / "seeder"  # the apps must not find the seeder's own copy
    older = command("git", "-C", str(base), "rev-parse", "HEAD").strip()
    oldest = command("git", "-C", str(base), "rev-parse", "HEAD^").strip()
    command("git", "-C", str(base), "checkout", "-q", "--detach", oldest)
    receipt: dict = {"oldest": oldest, "older": older, "commit": commit}
    with Swarm(work, first, str(seeder)) as swarm, Source(work, swarm, oldest, commit) as host:
        step("install the older build")
        host.install(base)
        command("sudo", "dpkg", "--remove", "--force-depends", *GONE)
        need(not [name for name in NAMES if shutil.which(name)], "a program is still installed")
        step("start the older build")
        host.start()
        need(host.build() == oldest, f"installed {oldest}, running {host.build()}")
        step("its first update, at the next start")
        host.become_managed(older)
        receipt["before"] = {"build": host.build(), "offered": host.room.state().get("link_capabilities")}
        need(receipt["before"]["offered"].get("magnet") is not True, "the old build needs no repair")
        step("play a film, and publish a new commit meanwhile")
        with Cast(host, long_film) as film:
            host.publish(commit)
            time.sleep(300)  # the service looks every two minutes
            receipt["film_while_an_update_waits"] = film.undisturbed()
            need(host.build() == older, "the service changed its build during a film")
        step("the film is over: let it update itself")
        receipt["updated_after_seconds"] = host.update()
        step("wait for downloads, then download")
        host.download("after the update")
        receipt["downloads"], ours = host.receipts, host.copies()
        receipt["the_host_saw"] = list(host.shown)
        need(sorted(ours) == sorted(NAMES), f"our programs are {sorted(ours)}")
        host.stop()
        swarm.__exit__()
        with Swarm(work, second, str(seeder)) as host.swarm:
            host.start()
            step("restarted: download again")
            host.download("after a restart")
            need(host.build() == commit and host.copies() == ours, "a restart fetched the programs again")
            host.stop()
            step("remove one program")
            # It repairs itself: one program is gone, and a film is playing.
            host.start()
            host.ready()
            with Cast(host, long_film) as film:
                gone, began = Path(ours["slirp4netns"][0]), time.monotonic()
                gone.unlink()
                while not gone.is_file():
                    need(time.monotonic() - began < 720, f"the program did not come back: {host.why()}")
                    time.sleep(2)
                receipt["fetched_again_after_seconds"] = round(time.monotonic() - began)
                host.ready()
                time.sleep(30)
                receipt["film_during_setup"] = film.undisturbed()
            host.stop()
        step("take nft away")
        # And it never pretends: without nft there is no isolation.
        nft = shutil.which("nft", path="/usr/sbin:/usr/bin:/sbin") or ""
        need(nft, "nft is not installed")
        command("sudo", "mv", nft, nft + ".away")
        try:
            host.start()
            deadline = time.monotonic() + 180
            while host.room.state().get("link_magnet_setup") != "failed" and time.monotonic() < deadline:
                time.sleep(2)
            state = host.room.state()
            receipt["without_nft"] = {"says": host.why(), "offered": state.get("link_capabilities")}
            need(state.get("link_magnet_setup") == "failed" and "nftables" in receipt["without_nft"]["says"]
                 and receipt["without_nft"]["offered"].get("magnet") is not True,
                 f"without nft: {json.dumps(receipt['without_nft'])}")
        finally:
            command("sudo", "mv", nft + ".away", nft)
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--base", type=Path, required=True, help="checkout of the older build")
    parser.add_argument("--commit", required=True, help="the commit its updater is to fetch")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    require_disposable(dict(os.environ))
    work = Path.home() / "unattended"
    work.mkdir()
    shutil.copy2(shutil.which("aria2c") or "", work / "seeder")
    try:
        result = {"ok": True, **source_install(args.base.resolve(), args.commit, work)}
    except (LifecycleError, OSError, AssertionError, subprocess.SubprocessError) as exc:
        result = {"ok": False, "problem": f"{type(exc).__name__}: {exc}"}
    args.report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
