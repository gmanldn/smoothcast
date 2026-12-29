#!/usr/bin/env python3
"""Install the exact MSI under adverse conditions on disposable Windows (#532).

The lifecycle smoke proves the clean path. This proves the installer still
ends in a complete, byte-exact installation, or refuses cleanly, when the
machine is not clean:

* a damaged earlier copy already sits in the install folder (stale files, a
  modified payload file, a garbage executable) and Windows has no record of it;
* installed files are damaged or deleted and the user runs the default repair;
* SmoothCast left files of its own in its folders before removal;
* someone asks for an all-users install of this per-user package.

Headless: never opens the GUI or a receiver. ``--dry-run`` writes the evidence
contract off Windows without touching Windows Installer.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import platform
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from msi_install_contract import InstallerError, source_commit, verify_candidate  # noqa: E402
import smoke_windows_msi as smoke  # noqa: E402
import msi_upgrade_matrix as upgrade  # noqa: E402

SCHEMA = "smoothcast-windows-msi-adverse/1"
ALL_USERS_MESSAGE = "SmoothCast installs for the signed-in user only."
GARBAGE = b"stale bytes from a damaged earlier SmoothCast copy\n" * 64
STALE_NAME = "zz-stale-leftover.dll"
STEPS = (
    "install_over_damaged_copy",     # unregistered dirty folder -> exact payload
    "default_repair_after_damage",   # msiexec /fomus heals app-owned subfolders
    "uninstall_with_leftovers",      # runtime-created files do not keep folders alive
    "all_users_install_refused",     # ALLUSERS=1 fails before changing anything
    "uninstall_with_file_in_use",    # a running app holds a file: no corruption, honest code
    "reinstall_after_in_use_removal",  # the next install still ends byte-exact
)
# Windows Installer may finish a removal that hit a locked file and ask for a
# restart (3010). That is honest. Failure (1603), a hang or a half-registered
# product is not. 1641 means it restarted the machine itself.
IN_USE_ACCEPTED = (0, 3010)
HOLDER = """import os, sys, time
held, marker, stop = sys.argv[1:4]
handle = open(held, 'rb')
open(marker, 'w').write('held')
deadline = time.time() + 600
while not os.path.exists(stop) and time.time() < deadline:
    time.sleep(0.2)
"""


class AdverseError(InstallerError):
    """An adverse-condition invariant did not hold."""


def command(executable: Path, switch: str, msi: Path, log: Path, *properties: str) -> list[str]:
    """Noninteractive, non-rebooting argv. ``properties`` are fixed literals."""
    if switch not in {"/i", "/fomus", "/x"}:
        raise AdverseError("unsupported MSI switch")
    if not all(path.is_absolute() for path in (executable, msi, log)):
        raise AdverseError("MSI command requires absolute paths")
    if executable.name.lower() != "msiexec.exe" or msi.suffix.lower() != ".msi":
        raise AdverseError("invalid Windows Installer executable or package")
    if any(item not in {"ALLUSERS=1"} for item in properties):
        raise AdverseError("unsupported MSI property")
    return [str(executable), switch, str(msi), *properties, "/qn", "/norestart", "/L*v", str(log)]


def run(argv: list[str], *, timeout: int = 300, runner=subprocess.run) -> int:
    """Exit code of one bounded msiexec run; a timeout leaves the target unknown."""
    try:
        return runner(argv, stdin=subprocess.DEVNULL, capture_output=True,
                      timeout=timeout, check=False).returncode
    except subprocess.TimeoutExpired as exc:
        raise AdverseError("MSI operation timed out; discard the target") from exc
    except OSError as exc:
        raise AdverseError("could not start Windows Installer") from exc


class Holder:
    """A process, outside this harness's process tree, that keeps one file open.

    Stands in for the running app. Windows Installer's Restart Manager shuts
    down what holds an installed file; the first native attempt lost the whole
    harness when the holder was its child, so on Windows the holder is created
    through WMI (parented by the WMI provider, not this process). It signals
    readiness and receives its release through marker files, never a pipe."""

    def __init__(self, directory: Path, held: Path) -> None:
        self.script = directory / "holder.py"
        self.marker, self.stop = directory / "holder.ready", directory / "holder.stop"
        self.script.write_text(HOLDER, encoding="utf-8")
        argv = [sys.executable, "-I", str(self.script), str(held), str(self.marker), str(self.stop)]
        self.pid = self._start(argv)
        for _ in range(100):
            if self.marker.exists():
                return
            time.sleep(0.1)
        self.release()
        raise AdverseError("could not hold the file open for the in-use check")

    @staticmethod
    def _start(argv: list[str]) -> int:
        if os.name != "nt":
            return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL).pid
        command = " ".join(f'"{part}"' for part in argv).replace("'", "''")
        script = ("$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
                  f"-Arguments @{{CommandLine='{command}'}}; "
                  "if ($r.ReturnValue -ne 0) { exit 3 }; $r.ProcessId")
        done = subprocess.run(["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
                              capture_output=True, text=True, timeout=60, check=False)
        digits = done.stdout.strip().splitlines()[-1:] or [""]
        if done.returncode or not digits[0].isdigit():
            raise AdverseError(f"could not start the holder outside the harness ({done.returncode})")
        return int(digits[0])

    def alive(self) -> bool:
        if os.name != "nt":
            try:
                os.kill(self.pid, 0)    # POSIX only: signal 0 just probes
            except OSError:
                return False
            stat = Path(f"/proc/{self.pid}/stat")
            if stat.exists():
                return "Z" not in stat.read_text(encoding="utf-8", errors="replace").split(")")[-1][:3]
            if Path("/proc/self").exists():
                return False            # procfs host and the process is gone
            # No procfs (macOS): ask ps for the state; a zombie is not alive.
            state = subprocess.run(["ps", "-o", "stat=", "-p", str(self.pid)], capture_output=True,
                                   text=True, timeout=30, check=False).stdout.strip()
            return bool(state) and not state.startswith("Z")
        out = subprocess.run(["tasklist", "/FI", f"PID eq {self.pid}", "/NH", "/FO", "CSV"],
                             capture_output=True, text=True, timeout=30, check=False).stdout
        return f'"{self.pid}"' in out

    def release(self) -> None:
        self.stop.write_text("stop", encoding="utf-8")
        for _ in range(100):
            if not self.alive():
                return
            time.sleep(0.1)


def log_text(log: Path) -> str:
    raw = log.read_bytes()
    return raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", "replace")


def victims(manifest: dict) -> dict[str, str]:
    """Deterministic payload files to damage: one directly in ``_internal`` and
    the deepest one below it, so both a shallow and a nested folder are swept."""
    inside = sorted(entry["path"] for entry in manifest["files"]
                    if entry["path"].startswith("_internal/"))
    shallow = [path for path in inside if path.count("/") == 1]
    nested = [path for path in inside if path.count("/") >= 2]
    if not shallow or not nested:
        raise AdverseError("payload has no shallow and nested _internal files to damage")
    return {"shallow": shallow[0],
            "nested": max(nested, key=lambda path: (path.count("/"), path))}


def _local(root: Path, relative: str) -> Path:
    return root.joinpath(*PurePosixPath(relative).parts)


def _damage(path: Path) -> None:
    """Replace a file with garbage that Windows Installer sees as user-modified."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(GARBAGE)
    later = time.time() + 86400
    os.utime(path, (later, later))     # modified after created: "do not overwrite"


def seed_damaged_copy(install: Path, manifest: dict) -> list[str]:
    """Lay down what a broken earlier copy leaves behind. Returns relative paths.

    The install root and every folder above a seeded file exist before the
    installer runs; ``folders_above`` names them."""
    chosen = victims(manifest)
    seeded = [smoke.windows_payload.CLI_EXE, chosen["shallow"], chosen["nested"],
              f"_internal/{STALE_NAME}",
              str(PurePosixPath(chosen["nested"]).parent / STALE_NAME)]
    for relative in seeded:
        _damage(_local(install, relative))
    return seeded


def damage_installed(install: Path, manifest: dict) -> list[str]:
    """Damage an installed tree the way a failed copy or a cleaner tool would."""
    chosen = victims(manifest)
    _damage(_local(install, chosen["shallow"]))
    _local(install, chosen["nested"]).unlink()
    stale = f"_internal/{STALE_NAME}"
    _damage(_local(install, stale))
    return [chosen["shallow"], chosen["nested"], stale]


def leave_runtime_files(install: Path, manifest: dict) -> list[str]:
    chosen = victims(manifest)
    left = ["_internal/runtime-cache.tmp",
            str(PurePosixPath(chosen["nested"]).parent / "runtime-cache.tmp")]
    for relative in left:
        _local(install, relative).write_bytes(b"created while running\n")
    return left


def remaining(install: Path) -> list[str]:
    """Every path still under ``install``; folders carry a trailing slash."""
    return sorted(item.relative_to(install).as_posix() + ("/" if item.is_dir() else "")
                  for item in install.rglob("*"))


def snapshot(install: Path) -> list[tuple[str, int]]:
    """(path, size) of everything under ``install``; empty when it does not exist."""
    if not install.exists():
        return []
    return [(item, (install / item.rstrip("/")).stat().st_size if not item.endswith("/") else 0)
            for item in remaining(install)]


def folders_above(files: list[str]) -> set[str]:
    """Every folder (trailing slash) that must exist for ``files`` to exist."""
    return {"/".join(parts[:depth]) + "/" for relative in files
            for parts in [PurePosixPath(relative).parts] for depth in range(1, len(parts))}


def leftovers_after_uninstall(install: Path, precreated: set[str]) -> tuple[list[str], list[str]]:
    """Split what an uninstall left into (files or unexpected folders, tolerated folders).

    Windows Installer removes only folders it created. A folder that already
    existed before the install (here: the damaged earlier copy) may stay, empty.
    Anything that is a file, or a folder nobody pre-created, is a real defect.
    """
    if not install.exists():
        return [], []
    try:
        found = remaining(install)
    except OSError as exc:
        return [f"<unreadable: {exc.__class__.__name__}>"], []
    tolerated = [item for item in found if item.endswith("/") and item in precreated]
    bad = [item for item in found if item not in tolerated]
    return bad, tolerated


def record(*, commit: str, version: str | None, sha256: str | None, os_build: str,
           steps: dict[str, dict]) -> dict:
    return {"schema": SCHEMA, "commit": commit, "version": version, "sha256": sha256,
            "os_build": os_build, "steps": steps,
            "ok": list(steps) == list(STEPS) and all(s["status"] == "pass" for s in steps.values())}


def write_report(report: Path, result: dict) -> None:
    report.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n",
                      encoding="utf-8", newline="\n")


def run_matrix(directory: Path, report: Path, *, commit: str) -> dict:
    smoke.require_disposable(dict(os.environ), platform.system())
    steps: dict[str, dict] = {}
    msi, digest, version = smoke.candidate_from(directory)
    manifest = smoke._verified_payload_manifest(directory, version)
    windows = Path(os.environ["SystemRoot"]).resolve(strict=True)
    executable = windows / "System32" / "msiexec.exe"
    install = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "smoothcast"
    cli = install / smoke.windows_payload.CLI_EXE
    if not executable.is_file():
        raise AdverseError("trusted system msiexec missing")
    if install.exists() or upgrade.registered_version():
        raise AdverseError("existing SmoothCast installation; target is not clean")
    env = smoke.runtime_environment(dict(os.environ), windows)
    logs = report.parent / "msi-adverse-logs"
    logs.mkdir(parents=True, exist_ok=True)

    def msiexec(name: str, switch: str, *properties: str) -> int:
        verify_candidate(msi, digest)          # same bytes before every operation
        return run(command(executable, switch, msi, logs / f"{name}.log", *properties))

    def healthy(work: Path) -> None:
        smoke.check_installed_payload(install, manifest)
        smoke.check_installed_package(cli, version, env, work)
        if upgrade.registered_version() != version:
            raise AdverseError("product registration does not match the installed version")

    with tempfile.TemporaryDirectory(prefix="SmoothCast MSI adverse ") as temp:
        work = Path(temp)
        precreated: set[str] = set()
        for name in STEPS:
            try:
                if name == "install_over_damaged_copy":
                    seeded = seed_damaged_copy(install, manifest)
                    precreated = folders_above(seeded)
                    code = msiexec(name, "/i")
                    if code:
                        raise AdverseError(f"install over a damaged copy failed ({code})")
                    healthy(work)
                    detail = f"{len(seeded)} damaged or stale files replaced or removed; payload exact"
                elif name == "default_repair_after_damage":
                    damaged = damage_installed(install, manifest)
                    code = msiexec(name, "/fomus")
                    if code:
                        raise AdverseError(f"default repair failed ({code})")
                    healthy(work)
                    detail = f"{len(damaged)} damaged, deleted or stale files healed; payload exact"
                elif name == "uninstall_with_leftovers":
                    left = leave_runtime_files(install, manifest)
                    code = msiexec(name, "/x")
                    if code:
                        raise AdverseError(f"uninstall failed ({code})")
                    bad, tolerated = leftovers_after_uninstall(install, precreated)
                    if bad:
                        raise AdverseError("uninstall left files or folders it created: "
                                           + ", ".join(bad[:25]))
                    if upgrade.registered_version():
                        raise AdverseError("uninstall left the product registration")
                    detail = (f"{len(left)} runtime-created files removed, no file left, registration "
                              f"gone; {len(tolerated)} empty folders that existed before the install "
                              "were kept, as Windows Installer does")
                elif name == "uninstall_with_file_in_use":
                    # Fresh exact install first, so the held file is a real payload file.
                    code = msiexec("fresh_install_for_in_use", "/i")
                    if code:
                        raise AdverseError(f"install before the in-use check failed ({code})")
                    healthy(work)
                    held = _local(install, victims(manifest)["shallow"])
                    child = Holder(work, held)
                    try:
                        code = msiexec(name, "/x")
                        holder = ("was left running" if child.alive()
                                  else "was terminated by Windows Installer")
                    finally:
                        child.release()
                    if code not in IN_USE_ACCEPTED:
                        raise AdverseError(f"uninstall with {held.name} in use returned {code}; "
                                           f"accepted {IN_USE_ACCEPTED}")
                    if upgrade.registered_version():
                        raise AdverseError("uninstall with a file in use left a registered product")
                    detail = (f"uninstall with {held.name} held open returned {code} "
                              f"({'finished' if code == 0 else 'asks for a restart'}); the process "
                              f"holding it {holder}; product unregistered")
                elif name == "reinstall_after_in_use_removal":
                    code = msiexec(name, "/i")
                    if code:
                        raise AdverseError(f"reinstall after an in-use removal failed ({code})")
                    healthy(work)
                    detail = "reinstall after an in-use removal succeeded; payload exact"
                else:
                    before = snapshot(install)
                    code = msiexec(name, "/i", "ALLUSERS=1")
                    if code != 1603:
                        raise AdverseError(f"all-users install returned {code}, expected refusal 1603")
                    if ALL_USERS_MESSAGE not in log_text(logs / f"{name}.log"):
                        raise AdverseError("all-users install failed without the authored refusal")
                    if snapshot(install) != before:
                        raise AdverseError("refused all-users install changed the install folder")
                    if upgrade.registered_version():
                        raise AdverseError("refused all-users install registered a product")
                    detail = "refused with the authored message; install folder unchanged, nothing registered"
                steps[name] = {"status": "pass", "detail": detail}
            except Exception as exc:  # noqa: BLE001 - evidence must survive any harness fault
                steps[name] = {"status": "fail",
                               "detail": f"{type(exc).__name__}: {str(exc)[:1100]}"}
                break
            finally:
                write_report(report, record(commit=commit, version=version, sha256=digest,
                                            os_build=platform.version(), steps=steps))
    return record(commit=commit, version=version, sha256=digest,
                  os_build=platform.version(), steps=steps)


def dry_run() -> dict:
    return record(commit="", version=None, sha256=None, os_build="",
                  steps={name: {"status": "untested", "detail": "dry run"} for name in STEPS})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--candidate-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--commit", default=source_commit(os.environ))
    parser.add_argument("--dry-run", action="store_true",
                        help="write the untested contract without running msiexec")
    options = parser.parse_args(argv)
    report = options.report.absolute()
    report.parent.mkdir(parents=True, exist_ok=True)
    try:
        result = dry_run() if options.dry_run else run_matrix(
            options.candidate_dir, report, commit=options.commit)
    except (InstallerError, OSError, subprocess.SubprocessError) as exc:
        result = record(commit=options.commit, version=None, sha256=None,
                        os_build=platform.version(),
                        steps={"preflight": {"status": "fail", "detail": str(exc)[:400]}})
        print(f"MSI adverse matrix failed before its steps: {exc}", file=sys.stderr)
    report.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n",
                      encoding="utf-8", newline="\n")
    for name, step in result["steps"].items():
        print(f"{step['status']:>8}  {name}: {step['detail']}")
    return 0 if result["ok"] or options.dry_run else 1


if __name__ == "__main__":
    raise SystemExit(main())
