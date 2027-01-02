#!/usr/bin/env python3
"""Prove install, upgrade, rollback, repair and removal of one native .deb (#8400, #10361).

    deb_lifecycle.py --package FILE.deb --target ubuntu-26.04 --commit SHA --report OUT.json

Runs only on a disposable hosted Linux worker: it really installs and removes packages.
An older and a deliberately uninstallable newer package are repacked from the candidate in
a temporary directory, so no second PyInstaller build is needed and neither can be uploaded
as a release file. The settings file written first must survive every step unchanged. The
report is the evidence ``rolling_installers.py`` requires; a failed step is recorded, never
skipped. No GUI, receiver, feed or signing key is involved.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Callable

SCHEMA = "smoothcast-deb-lifecycle/1"
STEPS = ("install", "headless", "cast", "upgrade", "downgrade_refused",
         "failed_upgrade_keeps_previous", "repair", "remove", "settings_retained")
PACKAGED_CAST = Path(__file__).with_name("packaged_cast.py")
SETTINGS = b'{"deb_lifecycle_fixture":"must-survive"}\n'
LIBRARY = "usr/lib/smoothcast"
HELPER = f"{LIBRARY}/link-namespace"  # setuid root, in the Ubuntu packages only (#10498)
RETIRED = f"{LIBRARY}/retired-in-the-next-version.txt"
# Owned by dpkg on every target: a package shipping it is refused while unpacking.
FOREIGN = "usr/share/dpkg/cputable"
Run = Callable[..., "subprocess.CompletedProcess[str]"]


class LifecycleError(RuntimeError):
    """The package broke an invariant or may not be tested here."""


def require_disposable(environ: dict[str, str]) -> None:
    required = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
                "RUNNER_OS": "Linux", "SMOOTHCAST_TEST_CONTEXT": "1"}
    if any(environ.get(key) != value for key, value in required.items()):
        raise LifecycleError("package changes are allowed only on a disposable hosted Linux worker")


class Hung(subprocess.TimeoutExpired):
    """Ended at the limit. It says what the command had written until then, such as apt's last step."""

    def __str__(self) -> str:
        said = [part.decode("utf-8", "replace") if isinstance(part, bytes) else part or "" for part in (self.stdout, self.stderr)]
        return f"{super().__str__()}; its last output: {said[0][-2000:]!r}; its last errors: {said[1][-2000:]!r}"


def run_command(args: list[str], *, env: dict[str, str] | None = None,
                seconds: float = 600) -> "subprocess.CompletedProcess[str]":
    try:
        return subprocess.run(args, env=env, capture_output=True, text=True, timeout=seconds, check=False)
    except subprocess.TimeoutExpired as exc:
        raise Hung(exc.cmd, exc.timeout, exc.stdout, exc.stderr) from None


def neighbours(version: str) -> tuple[str, str]:
    """An older and a newer version around the candidate."""
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise LifecycleError(f"not a three-part version: {version!r}")
    major, minor, patch = version.split(".")
    return "0.0.1", f"{major}.{minor}.{int(patch) + 1}"


class Lifecycle:
    def __init__(self, package: Path, target: str, commit: str, work: Path, *,
                 run: Run = run_command, root: Path = Path("/"), elevate: tuple[str, ...] = ()):
        self.package, self.target, self.commit = package, target, commit
        self.work, self.run, self.root, self.elevate = work, run, root, elevate
        self.steps = dict.fromkeys(STEPS, "pending")
        self.version = ""
        self.detail = ""
        self.env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8",
                    "HOME": str(work / "home"), "SMOOTHCAST_TEST_CONTEXT": "1"}
        for name in ("CONFIG", "CACHE", "DATA", "STATE"):
            self.env[f"XDG_{name}_HOME"] = str(work / "home" / name.lower())
        self.settings = work / "home" / "config" / "smoothcast" / "config.json"

    # -- helpers ---------------------------------------------------------
    def must(self, args: list[str], why: str, *, env: dict[str, str] | None = None) -> str:
        done = self.run(args, env=env)
        if done.returncode:
            raise LifecycleError(f"{why}: exit {done.returncode}: {(done.stderr or done.stdout)[-6000:]}")
        return done.stdout

    def apt(self, *args: str) -> "subprocess.CompletedProcess[str]":
        return self.run([*self.elevate, "env", "DEBIAN_FRONTEND=noninteractive",
                         "apt-get", "install", "-y", *args])

    def apt_ok(self, why: str, *args: str) -> None:
        done = self.apt(*args)
        if done.returncode:
            raise LifecycleError(f"{why}: exit {done.returncode}: {(done.stderr or done.stdout)[-600:]}")

    def field(self, name: str) -> str:
        return self.must(["dpkg-deb", "-f", str(self.package), name], f"cannot read {name}").strip()

    def installed(self) -> str:
        done = self.run(["dpkg-query", "-W", "-f=${Status}|${Version}", "smoothcast"])
        status, _, version = done.stdout.strip().partition("|")
        return version if done.returncode == 0 and status == "install ok installed" else ""

    def expect_healthy(self, version: str, helper: str = "4755") -> None:
        """Registered at this version, every packaged file intact, the helper's rights right, settings untouched."""
        found = self.installed()
        if found != version:
            raise LifecycleError(f"installed version is {found or 'none'}, expected {version}")
        drift = [line for line in self.run(["dpkg", "--verify", "smoothcast"]).stdout.splitlines()
                 if line.strip() and "/usr/share/doc/" not in line]
        if drift:
            raise LifecycleError(f"installed files differ from the package: {drift[:5]}")
        if self.target.startswith("ubuntu-"):  # dpkg --verify compares contents, not owner or mode
            rights = self.must(["find", str(self.root / HELPER), "-printf", "%U:%G %m"], "no link helper").strip()
            if rights != f"0:0 {helper}":
                raise LifecycleError(f"the link helper's owner and mode are {rights}, expected 0:0 {helper}")
        self.expect_settings()

    def expect_settings(self) -> None:
        if not self.settings.is_file() or self.settings.read_bytes() != SETTINGS:
            raise LifecycleError("the user's settings changed")

    def expect_runs(self) -> None:
        """The frozen build names this version and commit and passes its own checks."""
        cli = str(self.root / LIBRARY / "SmoothCastCLI")
        text = self.must([str(self.root / "usr/bin/smoothcast"), "--version"], "--version", env=self.env)
        if text.strip() != f"SmoothCast v{self.version}+g{self.commit[:12]}":
            raise LifecycleError(f"unexpected version text {text.strip()!r}")
        self.must([cli, "--_smoothcast-package-check"], "package check", env=self.env)
        self.must([cli, "--_smoothcast-media-probe"], "media probe", env=self.env)

    def repack(self, name: str, version: str, extra: dict[str, bytes]) -> Path:
        """The candidate again under another version, with extra files."""
        tree, out = self.work / name, self.work / f"{name}.deb"
        self.must(["dpkg-deb", "-R", str(self.package), str(tree)], f"cannot unpack for {name}")
        control = tree / "DEBIAN" / "control"
        text, count = re.subn(r"(?m)^Version: .*$", f"Version: {version}",
                              control.read_text(encoding="utf-8"))
        if count != 1:
            raise LifecycleError("candidate control file has no single Version field")
        control.write_text(text, encoding="utf-8")
        for relative, data in extra.items():
            path = tree / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        # Throwaway fixtures: compressing 50 MB twice only slows the lane down.
        self.must(["dpkg-deb", "-Znone", "--root-owner-group", "--build", str(tree), str(out)],
                  f"cannot build {name}")
        return out

    # -- steps -----------------------------------------------------------
    def prepare(self) -> None:
        expected = {"Package": "smoothcast", "Architecture": "amd64",
                    "Build-Target": self.target, "Source-Sha": self.commit}
        for name, value in expected.items():
            if self.field(name) != value:
                raise LifecycleError(f"package {name} is not {value}")
        self.version = self.field("Version")
        old, new = neighbours(self.version)
        if self.installed():
            raise LifecycleError("smoothcast is already installed; this worker is not clean")
        self.settings.parent.mkdir(parents=True)
        self.settings.write_bytes(SETTINGS)
        self.older = self.repack("older", old, {RETIRED: b"gone after the upgrade\n"})
        self.broken = self.repack("broken", new, {
            f"{LIBRARY}/SmoothCastCLI": b"#!/bin/sh\nexit 9\n", FOREIGN: b"not ours\n"})
        self.older_version = old

    def install(self) -> None:
        self.apt_ok("first install", str(self.package))
        self.expect_healthy(self.version)

    def headless(self) -> None:
        self.expect_runs()
        self.expect_settings()

    def cast(self) -> None:
        """The installed package delivers a film to a fake receiver on this worker (#10484)."""
        self.must([sys.executable, str(PACKAGED_CAST), str(self.root / LIBRARY / "SmoothCast")], "packaged cast")
        self.expect_healthy(self.version)

    def upgrade(self) -> None:
        self.apt_ok("return to the older package", "--allow-downgrades", str(self.older))
        self.expect_healthy(self.older_version)
        retired = self.root / RETIRED
        if not retired.is_file():
            raise LifecycleError("the older fixture did not install its own file")
        if self.target.startswith("ubuntu-"):
            self.override_survives()
        self.apt_ok("upgrade", str(self.package))
        self.expect_healthy(self.version)
        if retired.exists():
            raise LifecycleError("the upgrade left a file from the older version")
        self.expect_runs()

    def override_survives(self) -> None:
        """An administrator who took the helper's rights away keeps that choice over an upgrade."""
        rule, helper = [*self.elevate, "dpkg-statoverride"], str(self.root / HELPER)
        self.must([*rule, "--update", "--add", "root", "root", "0755", helper], "cannot add the override")
        try:
            self.apt_ok("upgrade under an override", str(self.package))
            self.expect_healthy(self.version, "755")
        finally:
            self.must([*rule, "--remove", helper], "cannot remove the override")
        self.apt_ok("return to the older package without it", "--allow-downgrades", str(self.older))
        self.expect_healthy(self.older_version)

    def downgrade_refused(self) -> None:
        if self.apt(str(self.older)).returncode == 0:
            raise LifecycleError("an older package replaced a newer one without being asked to")
        self.expect_healthy(self.version)

    def failed_upgrade_keeps_previous(self) -> None:
        foreign = self.root / FOREIGN
        before = foreign.read_bytes()
        if self.apt(str(self.broken)).returncode == 0:
            raise LifecycleError("the deliberately broken package installed")
        if foreign.read_bytes() != before:
            raise LifecycleError("the broken package replaced another package's file")
        self.expect_healthy(self.version)
        self.expect_runs()

    def repair(self) -> None:
        cli = self.root / LIBRARY / "SmoothCastCLI"
        self.must([*self.elevate, "truncate", "-s", "0", str(cli)], "cannot damage the install")
        self.must([*self.elevate, "rm", "--", str(self.root / LIBRARY / "SmoothCast")],
                  "cannot damage the install")
        self.apt_ok("repair", "--reinstall", str(self.package))
        self.expect_healthy(self.version)
        self.expect_runs()

    def remove(self) -> None:
        self.must([*self.elevate, "env", "DEBIAN_FRONTEND=noninteractive",
                   "apt-get", "purge", "-y", "smoothcast"], "remove")
        left = [name for name in ("usr/bin/smoothcast", LIBRARY) if (self.root / name).exists()]
        if self.installed() or left:
            raise LifecycleError(f"removal left {left or 'the registration'}")

    def settings_retained(self) -> None:
        self.expect_settings()

    def execute(self) -> dict:
        """Run every step in order; stop at the first failure and say which it was."""
        current = "prepare"
        try:
            self.prepare()
            for current in STEPS:
                getattr(self, current)()
                self.steps[current] = "pass"
        except (LifecycleError, OSError, subprocess.SubprocessError) as exc:
            if current in self.steps:
                self.steps[current] = "fail"
            self.detail = f"{current}: {exc}"
        return {"schema": SCHEMA, "target": self.target, "commit": self.commit,
                "version": self.version, "sha256": hashlib.sha256(self.package.read_bytes()).hexdigest(),
                "ok": all(value == "pass" for value in self.steps.values()),
                "steps": self.steps, "detail": self.detail}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        require_disposable(dict(os.environ))
    except LifecycleError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    elevate = () if os.geteuid() == 0 else ("sudo",)
    with tempfile.TemporaryDirectory(prefix="sc-deb-lifecycle-") as work:
        # apt's own user reads local packages from here.
        os.chmod(work, 0o755)
        check = Lifecycle(args.package.resolve(), args.target, args.commit, Path(work), elevate=elevate)
        try:
            report = check.execute()
        finally:
            if check.installed():
                run_command([*elevate, "apt-get", "purge", "-y", "smoothcast"])
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
