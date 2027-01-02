#!/usr/bin/env python3
"""Qualify the isolated link worker of one installed native .deb (#9905).

    deb_link_worker.py --package FILE.deb --target ubuntu-26.04 --commit SHA --report OUT.json

Runs only on a disposable hosted Linux worker, as an ordinary user with passwordless sudo.
It proves that the package brings every tool even where apt leaves out recommended packages; that
the app still starts, and names what is missing, when the tools are taken away; and that its own
``--link-check`` qualifies both launchers with its attack test. Then aria2c and ffprobe read
small generated files through the qualified launcher. Every step runs and is recorded, so a
failure shows how far it got.

Ubuntu's own AppArmor setting refuses the launchers, and the packages carry a helper for that.
There the check requires full qualification with the setting still on, one magnet through the
installed app from our own seeder on this machine (``controlled_swarm.py``), the same download
cancelled, cut off by a restart and left by its seeder (``swarm_cases.py``), and a cast. It also
takes the helper's rights away for a moment: the app must then name Ubuntu's limit, for exactly
that reason, with nothing half set up. No outside torrent peer, tracker or media source is used.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import wave

sys.path.insert(0, str(Path(__file__).resolve().parent))
import controlled_swarm
import swarm_cases
import unattended_swarm
from deb_lifecycle import LifecycleError, Run, require_disposable, run_command

SCHEMA = "smoothcast-deb-link-worker/1"
STEPS = ("tools_come_with_the_package", "files_are_root_owned", "http_worker_qualified",
         "peer_worker_qualified", "local_files_through_peer_worker", "unattended_downloads", "without_tools")
# The limit is asked for last, so it was on for everything before it.
UBUNTU_STEPS = (*STEPS[:-1], "authorised_swarm_acquisition", "swarm_cancel", "swarm_stop", "swarm_kill",
                "swarm_failure", "casting_still_works", "ubuntu_limit_is_the_known_one",
                "limit_explained_without_helper", STEPS[-1])
# Everything else is refused, so a new target has to state what it can do.
TARGET_STEPS = {
    "debian-13": STEPS,
    "ubuntu-26.04": UBUNTU_STEPS,
    "ubuntu-24.04": UBUNTU_STEPS,
}
LIMIT = "kernel/apparmor_restrict_unprivileged_userns"
LAUNCHER_FILES = ("link-sandbox", "link-qualification.json")
PACKAGED_CAST = Path(__file__).with_name("packaged_cast.py")
# What the system says, and what the app must then tell its user, word for word.
UNSHARE_DENIED = "unshare: write failed /proc/self/uid_map: Operation not permitted"
BWRAP_DENIED = "bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted"
NO_DOWNLOADS = ("Ubuntu's AppArmor setting blocks the isolated space magnet downloads need. "
                "On Ubuntu they work only in SmoothCast's .deb package with its own helper")
SEARCH_WORKS = "; magnet search is not affected"
NOTHING = ("Ubuntu's AppArmor setting blocks the isolated space magnet search and downloads need. "
           "On Ubuntu they work only in SmoothCast's .deb package with its own helper")
APP = "/usr/bin/smoothcast"
SANDBOX = Path("/usr/lib/smoothcast/_internal/sandbox")
HELPER = "/usr/lib/smoothcast/link-namespace"
# Hosted images may already have these; a user's computer may not.
DOWNLOAD_ONLY = ("aria2", "bubblewrap", "quickjs", "slirp4netns")
ENGINES = {"--setup-http": ("curl", "ffprobe", "yt-dlp"), "--setup-peer": ("aria2c", "curl", "ffprobe", "yt-dlp")}
PACKAGED = {"yt-dlp": "/usr/lib/smoothcast/yt-dlp"}  # the package's own; the rest are the system's (#10696)
KERNEL_FACTS = ("kernel/osrelease", "kernel/apparmor_restrict_unprivileged_userns",
                "kernel/unprivileged_userns_clone", "user/max_user_namespaces")


def package_names(field: str) -> list[str]:
    return [part.split("(")[0].strip() for part in field.split(",") if part.strip()]


def fixture_torrent(name: str, data: bytes) -> bytes:
    """A one-piece torrent with no tracker, seed or peer."""
    info = (b"d6:lengthi%de4:name%d:%s12:piece lengthi16384e6:pieces20:%s7:privatei1ee"
            % (len(data), len(name), name.encode(), hashlib.sha1(data, usedforsecurity=False).digest()))
    return b"d4:info" + info + b"e"


def write_tone(folder: Path) -> None:
    """One second of silence and its torrent."""
    with wave.open(str(folder / "tone.wav"), "wb") as sound:
        sound.setnchannels(1)
        sound.setsampwidth(2)
        sound.setframerate(8000)
        sound.writeframes(b"\0\0" * 8000)
    (folder / "tone.torrent").write_bytes(fixture_torrent("tone.wav", (folder / "tone.wav").read_bytes()[:16384]))


def local_calls(folder: Path) -> list[list[str]]:
    """The app's own torrent and media calls, on that file: it is complete, so no peer is asked.

    Ubuntu's helper accepts nothing else; tests/test_link_app_calls.py holds them to its list.
    """
    return [["/usr/bin/aria2c", "--no-conf=true", "--enable-rpc=false", "--seed-time=0", "--enable-dht=false",
             "--enable-dht6=false", "--bt-enable-lpd=false", "--enable-peer-exchange=false", "--file-allocation=none",
             "--bt-max-peers=32", "--max-overall-download-limit=8M", "--max-overall-upload-limit=128K",
             "--summary-interval=1", "--human-readable=false", "--bt-stop-timeout=20",
             f"--dht-file-path={folder}/dht.dat", "--allow-overwrite=false", "--auto-file-renaming=false",
             f"--dir={folder}", "--select-file=1", "--check-integrity=true", "--", f"{folder}/tone.torrent"],
            ["/usr/bin/ffprobe", "-max_alloc", "268435456", "-v", "error", "-protocol_whitelist", "file,pipe",
             "-show_entries", "stream=codec_type,nb_frames,start_time", "-of", "json", f"{folder}/tone.wav"]]


class LinkWorker:
    def __init__(self, package: Path, work: Path, *, target: str = "debian-13", run: Run = run_command):
        self.package, self.run, self.work = package, run, work
        self.steps = TARGET_STEPS[target]
        self.search_expected = target != "ubuntu-24.04"  # without the helper
        # The account's own home, as in real use: the launchers mask that folder.
        self.env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LC_ALL": "C.UTF-8",  # no sbin, as on a desktop
                    "HOME": str(Path.home()), "SMOOTHCAST_TEST_CONTEXT": "1"}
        self.reports: dict[str, object] = {}
        self.missing_dependency_reports: dict[str, object] = {}
        self.launcher = ""
        self.refusals: dict[str, str] = {}
        self.swarm: dict[str, object] = {}
        self.swarm_cases: dict[str, dict] = {}
        self.unattended: dict[str, object] = {}
        self.without_helper_reports: dict[str, object] = {}

    def apt(self, *args: str) -> None:
        done = self.run(["sudo", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get", *args])
        if done.returncode:
            raise LifecycleError(f"apt-get {args[0]}: {(done.stderr or done.stdout)[-600:]}")

    def installed(self, name: str) -> bool:
        done = self.run(["dpkg-query", "-W", "-f=${Status}", name])
        return done.returncode == 0 and done.stdout.strip() == "install ok installed"

    def link_check(self, mode: str, *, missing_dependencies: bool = False) -> tuple[int, dict]:
        done = self.run([APP, "--link-check", mode], env=self.env)
        try:
            report = json.loads(done.stdout)
        except ValueError:
            raise LifecycleError(f"{mode} printed no report: {(done.stderr or done.stdout)[-600:]}") from None
        if not isinstance(report, dict):
            raise LifecycleError(f"{mode} printed a non-object report")
        receipts = self.missing_dependency_reports if missing_dependencies else self.reports
        receipts[mode] = {**report, "exit": done.returncode}
        return done.returncode, report

    def without_tools(self) -> None:
        """A person can force the tools out; the app must then say what is missing."""
        present = [name for name in DOWNLOAD_ONLY if self.installed(name)]
        done = self.run(["sudo", "dpkg", "--remove", "--force-depends", *present])
        if done.returncode:
            raise LifecycleError(f"dpkg --remove: {done.stderr[-600:]}")
        try:
            self.named_when_missing()
        finally:
            self.apt("install", "-y", "--fix-broken")

    def named_when_missing(self) -> None:
        for probe in ("--_smoothcast-package-check", "--_smoothcast-media-probe"):
            if self.run(["/usr/lib/smoothcast/SmoothCastCLI", probe], env=self.env).returncode:
                raise LifecycleError(f"{probe} failed without the tools")
        for mode in ("--setup-http", "--setup-peer"):
            code, report = self.link_check(mode, missing_dependencies=True)
            repair = str(report.get("repair", ""))
            if code == 0 or "nstall" not in repair or "reinstall" in repair.lower():
                raise LifecycleError(f"{mode} did not name the missing packages: {repair!r}")

    def tools_come_with_the_package(self) -> None:
        self.apt("remove", "-y", *DOWNLOAD_ONLY)
        self.apt("install", "-y", "--no-install-recommends", str(self.package))
        field = self.run(["dpkg-deb", "-f", str(self.package), "Depends"]).stdout
        missing = [name for name in package_names(field) if not self.installed(name)]
        if missing:  # fetch them, so the later steps still say something; this step stays failed
            self.refusals["apt"] = self.run(["apt-cache", "policy", *missing]).stdout[-1500:]
            self.apt("install", "-y", *missing)
        unnamed = {"aria2", "bubblewrap", "slirp4netns"} - set(package_names(field))
        if missing or unnamed:
            raise LifecycleError(f"the package left out {missing or sorted(unnamed)}")

    def files_are_root_owned(self) -> None:
        paths = [SANDBOX, *SANDBOX.rglob("*")]
        if not (SANDBOX / "scripts" / "link_sandbox_peer.py").is_file():
            raise LifecycleError("the package has no peer launcher")
        loose = [str(path) for path in paths if path.stat().st_uid or stat.S_IMODE(path.stat().st_mode) & 0o022]
        if loose:
            raise LifecycleError(f"another account could change {loose}")

    def qualified(self, mode: str, engines: tuple[str, ...]) -> None:
        code, report = self.link_check(mode)
        if code or not report.get("setup_launcher"):
            raise LifecycleError(f"{mode} setup exit {code} or missing launcher")
        checks = report.get("isolation_checks", {})
        failed = {name: value for name, value in checks.items() if value != "pass"}
        through = report.get("engines_via_launcher", {})
        if "setup_launcher" in report:
            self.launcher = str(report["setup_launcher"])
            for name in engines:
                done = self.staged([PACKAGED.get(name, f"/usr/bin/{name}"), "-version" if name == "ffprobe" else "--version"])
                if done.returncode:
                    self.refusals[f"{mode} {name}"] = f"exit {done.returncode}: {done.stderr[-400:]}"
        refused = [name for name in engines if through.get(name) != "executable"]
        staged_refused = [name for name in engines if f"{mode} {name}" in self.refusals]
        if report.get("isolation_verified") is not True or not checks or failed or refused or staged_refused:
            raise LifecycleError(f"not qualified: {report.get('isolation_detail') or report.get('repair')}; "
                                 f"checks {failed}; engines refused {refused}; staged engines refused {staged_refused}")
        if mode == "--setup-peer" and "peer_namespace_distinct" not in checks:
            raise LifecycleError(f"peer setup exit {code} without the peer checks")

    def ubuntu_limit_is_the_known_one(self) -> None:
        """Ask the system itself, without the app: is the reason still the one we know?"""
        if kernel_facts()[LIMIT] != "1":
            raise LifecycleError(f"the expectation is out of date: {LIMIT} is no longer 1 on this image; "
                                 "test this Ubuntu for full qualification")
        self.denied("unshare", ["unshare", "--user", "--map-root-user", "--net", "--", "/bin/true"], UNSHARE_DENIED)
        bwrap = ["bwrap", "--ro-bind", "/", "/", "--unshare-net", "--", "/bin/true"]
        if not self.search_expected:
            self.denied("bwrap", bwrap, BWRAP_DENIED)
        elif (done := self.run(bwrap, env=self.env)).returncode:
            raise LifecycleError(f"bwrap no longer works here, so magnet search cannot: {done.stderr[-400:]}")

    def denied(self, name: str, args: list[str], reason: str) -> None:
        done = self.run(args, env=self.env)
        self.refusals[name] = f"exit {done.returncode}: {done.stderr[-400:]}"
        if done.returncode == 0:
            raise LifecycleError(f"the expectation is out of date: Ubuntu now allows {name}; "
                                 "test this Ubuntu for full qualification")
        if reason not in done.stderr:
            raise LifecycleError(f"{name} was refused for another reason: {self.refusals[name]}")

    def set_up(self) -> dict[str, bytes]:
        """The launcher and its qualification receipt, as far as they exist."""
        found = {}
        for path in (Path(self.env["HOME"]) / ".config").rglob("link-*"):  # wherever the app's folder is
            if path.name in LAUNCHER_FILES and path.is_file():
                found[path.name] = path.read_bytes()
        return found

    def refused_by_ubuntu(self, mode: str, script: str, engine: str, reason: str) -> None:
        staging = self.work / "staging"
        staging.mkdir(exist_ok=True)
        # The installed launcher itself, as the app's wrapper would start it.
        self.denied(script, ["sh", "-c", 'cd "$1" && shift && exec "$@"', "sh", str(staging), "/usr/bin/python3",
                             "-EsB", str(SANDBOX / "scripts" / script), f"/usr/bin/{engine}", "--version"], reason)
        before = self.set_up()
        if sorted(before) != sorted(LAUNCHER_FILES):  # from the qualification before this
            raise LifecycleError(f"before {mode} the launcher files were {sorted(before)}")
        kept = self.reports.pop(mode, None)
        code, report = self.link_check(mode)
        self.without_helper_reports[mode] = self.reports.pop(mode)
        if kept is not None:
            self.reports[mode] = kept  # the qualification stays the evidence
        wanted = NO_DOWNLOADS + SEARCH_WORKS if self.search_expected else NOTHING
        if code != 1 or report != {"setup": "unsupported_or_failed", "repair": wanted}:
            raise LifecycleError(f"{mode} did not give Ubuntu's limit as the reason: exit {code}: {report}")
        if self.set_up() != before:
            raise LifecycleError(f"{mode} was refused but changed the launcher or its qualification")

    def http_worker_refused_by_ubuntu(self) -> None:
        self.refused_by_ubuntu("--setup-http", "link_sandbox_bwrap.py", "curl", BWRAP_DENIED)

    def peer_worker_refused_by_ubuntu(self) -> None:
        self.refused_by_ubuntu("--setup-peer", "link_sandbox_peer.py", "aria2c", UNSHARE_DENIED)

    def limit_explained_without_helper(self) -> None:
        """An owner may remove the helper's rights; the app must then refuse plainly, not half work."""
        if (done := self.run(["sudo", "chmod", "0755", HELPER])).returncode:
            raise LifecycleError(f"chmod: {done.stderr[-300:]}")
        try:
            if not self.search_expected:
                self.http_worker_refused_by_ubuntu()
            self.peer_worker_refused_by_ubuntu()
        finally:
            done = self.run(["sudo", "chmod", "4755", HELPER])
        if done.returncode:
            raise LifecycleError(f"chmod: {done.stderr[-300:]}")

    def authorised_swarm_acquisition(self) -> None:
        self.swarm = controlled_swarm.acquire(APP, self.work)

    def unattended_downloads(self) -> None:
        """A new profile, no setup and no press: one download, a restart, and another."""
        self.unattended = unattended_swarm.installed_package(APP, self.work)

    def interrupted(self, case: str) -> None:
        swarm_cases.run(APP, self.work, case, self.swarm_cases.setdefault(case, {}))

    def swarm_cancel(self) -> None:
        self.interrupted("cancel")

    def swarm_stop(self) -> None:
        self.interrupted("stop")

    def swarm_kill(self) -> None:
        self.interrupted("kill")

    def swarm_failure(self) -> None:
        self.interrupted("failure")

    def casting_still_works(self) -> None:
        done = self.run([sys.executable, str(PACKAGED_CAST), "/usr/lib/smoothcast/SmoothCast"])
        if done.returncode:
            raise LifecycleError(f"packaged cast: {(done.stderr or done.stdout)[-1500:]}")

    def staged(self, args: list[str]) -> "subprocess.CompletedProcess[str]":
        """One command through the current launcher, which makes only this folder writable."""
        staging = self.work / "staging"
        staging.mkdir(exist_ok=True)
        return self.run(["sh", "-c", 'cd "$1" && shift && exec "$@"', "sh",
                         str(staging), self.launcher, *args], env=self.env)

    def http_worker_qualified(self) -> None:
        self.qualified("--setup-http", ENGINES["--setup-http"])

    def peer_worker_qualified(self) -> None:
        self.qualified("--setup-peer", ENGINES["--setup-peer"])

    def local_files_through_peer_worker(self) -> None:
        if self.reports.get("--setup-peer", {}).get("isolation_verified") is not True:  # type: ignore[attr-defined]
            raise LifecycleError("the peer worker did not qualify")
        staging = self.work / "staging"
        staging.mkdir(exist_ok=True)
        write_tone(staging)
        for args, wanted in zip(local_calls(staging), ("tone.wav", '"audio"')):
            done = self.staged(args)
            if done.returncode or wanted not in done.stdout:
                raise LifecycleError(f"{args[0]}: exit {done.returncode}: {(done.stderr or done.stdout)[-400:]}")

    def execute(self) -> dict:
        steps, details = {}, {}
        for name in self.steps:
            try:
                getattr(self, name)()
                steps[name] = "pass"
            except Exception as exc:  # noqa: BLE001 - one broken check must not hide the others
                steps[name], details[name] = "fail", f"{type(exc).__name__}: {exc}"
        return {"ok": all(value == "pass" for value in steps.values()),
                "steps": steps, "details": details, "refusals": self.refusals, "link_check": self.reports,
                "without_tools_link_check": self.missing_dependency_reports,
                "without_helper_link_check": self.without_helper_reports, "swarm": self.swarm,
                "swarm_cases": self.swarm_cases, "unattended": self.unattended}


def kernel_facts(root: Path = Path("/proc/sys")) -> dict[str, str]:
    """What this machine allows, so a refusal can be told apart from a fault."""
    facts = {}
    for name in KERNEL_FACTS:
        try:
            facts[name] = (root / name).read_text(encoding="ascii").strip()
        except OSError:
            facts[name] = "absent"
    return facts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--target", required=True, choices=sorted(TARGET_STEPS))
    parser.add_argument("--commit", required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        require_disposable(dict(os.environ))
        if os.geteuid() == 0:
            raise LifecycleError("run as the ordinary user the app would run as")
    except LifecycleError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory(prefix="sc-deb-link-", dir="/var/tmp") as work:
        os.chmod(work, 0o755)
        report = {"schema": SCHEMA, "target": args.target, "commit": args.commit,
                  "sha256": hashlib.sha256(args.package.read_bytes()).hexdigest(), "kernel": kernel_facts(),
                  **LinkWorker(args.package.resolve(), Path(work), target=args.target).execute()}
    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    args.report.write_text(text, encoding="utf-8")
    print(text)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
