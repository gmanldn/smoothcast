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
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts"), str(Path(__file__).resolve().parent)]
from controlled_swarm import App, Swarm, command, make_film, need
from deb_lifecycle import LifecycleError, require_disposable

READY = 420.0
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
        found = [self.errors, *self.sandbox.root.rglob("core.log"), *self.sandbox.root.rglob("smoothcast*.log")]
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


# Run by the installed build's own Python when its updater refuses: which of its checks said no.
WHY_REFUSED = """
import subprocess, sys
from pathlib import Path
installed, tip = Path(sys.argv[1]), sys.argv[2]
sys.path[:0] = [str(installed / "setup"), str(installed / "src")]
import auto_update as a, managed_fetch as m, paths
root = paths.cache_dir() / "staged-develop"
stage, have = root / tip[:12], a.selected_revision(installed)
print("installed", have, "stage is an archive", m.is_archive_stage(stage), "holds", sorted(p.name for p in root.iterdir()))
for name, ask in (("stage", lambda: a._verify_stage(stage, tip, subprocess.run)),
                  ("forward", lambda: a.is_forward(stage, have, tip)),
                  ("history", lambda: a._sync_cache(root, a.ORIGIN, subprocess.run)),
                  ("ancestor", lambda: a._git("merge-base", "--is-ancestor", have, tip, cwd=root / ".cache.git")),
                  ("versions", lambda: [a.revision_version(stage, one) for one in (have, tip)]),
                  ("changes", lambda: a._git("status", "--porcelain", "--untracked-files=all", cwd=stage))):
    try:
        print(name, ask())
    except Exception as exc:
        print(name, type(exc).__name__, exc, getattr(exc, "stderr", ""), exc.__cause__)
"""


class Source(Unattended):
    """A source install in a profile of its own, updated by its own updater."""

    def __init__(self, work: Path, swarm: Swarm, older: str, commit: str):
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
        self.publish(older)
        shim = work / "bin" / "git"
        shim.parent.mkdir(parents=True)
        shim.write_text(f'#!/bin/sh\nexec /usr/bin/git -c url.file://{self.develop}.insteadOf={official} "$@"\n', encoding="utf-8")
        shim.chmod(0o755)
        self.env.pop("PYTHONPATH")  # the tests' own import hooks
        self.env.update(PATH=f"{shim.parent}:{self.env['PATH']}", SMOOTHCAST_NO_BROWSER="1",
                        SMOOTHCAST_PORTABLE_LATEST="0")  # start what is installed, as the service does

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
        with self.errors.open("ab") as log:
            subprocess.Popen(["/usr/bin/python3", self.app, "--web-daemon", "--minimised"], cwd=self.sandbox.root,
                             env=self.env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        self.enter()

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
            super().__exit__(*exc)

    def update(self) -> str:
        """A new commit is on develop: the installed build's own updater, as its timer runs it, until that answers."""
        self.publish(self.commit)
        said, deadline = "", time.monotonic() + 900
        while self.build() != self.commit:
            need(time.monotonic() < deadline, f"the update did not arrive, running {self.build()}: {said[-3000:]}")
            said += self.run(str(self.installed / ".venv/bin/python"), str(self.installed / "setup/auto_update.py"),
                             "--run", "--installed", str(self.installed))
            if said.count("could not be verified") >= 3:
                python = self.installed / ".venv/bin/python"
                raise LifecycleError("the updater refused our commit: " + self.run(
                    str(python), "-c", WHY_REFUSED, str(self.installed), self.commit))
            time.sleep(5)
        self.enter()
        return said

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
    seeder = work / "seeder"  # the apps must not find the seeder's own copy
    older = command("git", "-C", str(base), "rev-parse", "HEAD").strip()
    receipt: dict = {"older": older, "commit": commit}
    with Swarm(work, first, str(seeder)) as swarm, Source(work, swarm, older, commit) as host:
        step("install the older build")
        host.install(base)
        command("sudo", "dpkg", "--remove", "--force-depends", *GONE)
        need(not [name for name in NAMES if shutil.which(name)], "a program is still installed")
        step("start the older build")
        host.start()
        receipt["before"] = {"build": host.build(), "offered": host.room.state().get("link_capabilities")}
        need(receipt["before"]["build"] == older != commit, f"the older build is {older}, running {host.build()}")
        need(receipt["before"]["offered"].get("magnet") is not True, "the old build needs no repair")
        step("let it update itself")
        receipt["updater"] = host.update().splitlines()[-12:]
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
            # It repairs itself: one program is gone.
            Path(ours["slirp4netns"][0]).unlink()
            host.start()
            receipt["repaired_after_seconds"] = host.ready()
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
