"""Headless install/repair/uninstall of the exact MSI on a disposable CI worker.

The installed app also converts a short film with its own FFmpeg (#530).
No GUI, receiver, real-user machine, or claim of a pristine offline VM.
Upgrade fixtures and physical Windows qualification are separate gates.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import PurePosixPath

from msi_install_contract import (
    InstallerError, installer_command, run_installer, source_commit, verify_candidate,
)
import stage_watchdog
import windows_payload
from verify_frozen_artifact import ROOT, check_project_legal

_WINDOWS_DEVICE = re.compile(
    r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])", re.IGNORECASE
)
FAILURES = (InstallerError, OSError, subprocess.SubprocessError, stage_watchdog.StageTimeout)


def candidate_from(directory: Path) -> tuple[Path, str, str]:
    candidates = sorted(directory.glob("SmoothCast-*-x64.msi"))
    if len(candidates) != 1:
        raise InstallerError("expected exactly one versioned MSI")
    msi = candidates[0]
    name = re.fullmatch(r"SmoothCast-(\d+\.\d+\.\d+)-x64\.msi", msi.name)
    if not name:
        raise InstallerError("invalid canonical MSI filename")
    checksum = msi.with_name(msi.name + ".sha256")
    if checksum.is_symlink() or not checksum.is_file():
        raise InstallerError("missing regular MSI checksum")
    fields = checksum.read_text(encoding="ascii").split()
    if len(fields) != 2 or fields[1] != msi.name:
        raise InstallerError("MSI checksum filename mismatch")
    return msi.resolve(), verify_candidate(msi, fields[0]), name[1]


def _verified_payload_manifest(directory: Path, version: str) -> dict:
    """Read the manifest from the checksummed frozen archive paired with the MSI."""
    archives = sorted(directory.glob("smoothcast-windows.zip"))
    if len(archives) != 1:
        raise InstallerError("expected exactly one frozen Windows payload archive")
    archive = archives[0]
    checksum = archive.with_name(archive.name + ".sha256")
    if checksum.is_symlink() or not checksum.is_file():
        raise InstallerError("missing regular frozen payload checksum")
    fields = checksum.read_text(encoding="ascii").split()
    if len(fields) != 2 or fields[1] != archive.name:
        raise InstallerError("frozen payload checksum filename mismatch")
    digest = hashlib.sha256()
    with archive.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != fields[0].lower() or len(fields[0]) != 64:
        raise InstallerError("frozen payload SHA-256 mismatch")
    try:
        with zipfile.ZipFile(archive) as package:
            manifest_name = "SmoothCast/" + windows_payload.MANIFEST
            if package.namelist().count(manifest_name) != 1:
                raise InstallerError("frozen payload archive has no unique manifest")
            if package.getinfo(manifest_name).file_size > 4 * 1024 * 1024:
                raise InstallerError("frozen payload manifest exceeds the size limit")
            manifest = json.loads(package.read(manifest_name).decode("utf-8"))
    except (OSError, ValueError, UnicodeError, zipfile.BadZipFile) as exc:
        raise InstallerError(f"cannot read frozen payload manifest: {exc}") from None
    if (not isinstance(manifest, dict) or manifest.get("schema") != windows_payload.SCHEMA
            or manifest.get("platform") != windows_payload.PLATFORM
            or manifest.get("version") != version or not isinstance(manifest.get("files"), list)):
        raise InstallerError("frozen payload manifest does not match the MSI version/platform")
    seen: set[str] = set()
    for entry in manifest["files"]:
        if not isinstance(entry, dict):
            raise InstallerError("frozen payload manifest has a malformed file entry")
        relative = entry.get("path")
        parts = PurePosixPath(relative).parts if isinstance(relative, str) else ()
        if (not isinstance(relative, str) or not relative or "\\" in relative
                or PurePosixPath(relative).as_posix() != relative
                or PurePosixPath(relative).is_absolute()
                or any(part in ("", ".", "..") or part != part.strip()
                       or part.endswith(".") or any(ch in '<>:"|?*' or ord(ch) < 32 for ch in part)
                       or _WINDOWS_DEVICE.fullmatch(part.split(".", 1)[0].rstrip())
                       for part in parts)):
            raise InstallerError("frozen payload manifest has an unsafe file path")
        folded = relative.casefold()
        if folded in seen:
            raise InstallerError("frozen payload manifest has duplicate case-insensitive paths")
        seen.add(folded)
        if (not isinstance(entry.get("size"), int) or isinstance(entry.get("size"), bool)
                or entry["size"] < 0
                or not isinstance(entry.get("sha256"), str)
                or not re.fullmatch(r"[0-9a-fA-F]{64}", entry["sha256"])):
            raise InstallerError("frozen payload manifest has an invalid size or SHA-256")
        if len(relative) > windows_payload.MAX_RELATIVE_PATH:
            raise InstallerError("frozen payload manifest has a path over the Windows limit")
    if not {windows_payload.GUI_EXE.casefold(), windows_payload.CLI_EXE.casefold()} <= seen:
        raise InstallerError("frozen payload manifest is missing a required SmoothCast executable")
    return manifest


def check_installed_payload(install: Path, manifest: dict) -> None:
    """Require every installed payload path and byte to match the verified manifest."""
    try:
        actual_paths = windows_payload.payload_files(install)
    except (OSError, windows_payload.PayloadError) as exc:
        raise InstallerError(f"cannot inventory installed MSI payload: {exc}") from None
    entries = {entry["path"]: entry for entry in manifest["files"]}
    expected_paths = sorted(entries)
    if actual_paths != expected_paths:
        missing = sorted(set(expected_paths) - set(actual_paths))
        extra = sorted(set(actual_paths) - set(expected_paths))
        raise InstallerError(f"installed MSI paths differ from manifest; missing={missing[:5]}, "
                             f"extra={extra[:5]}")
    for relative in expected_paths:
        path = install.joinpath(*PurePosixPath(relative).parts)
        entry = entries[relative]
        if path.stat().st_size != entry["size"]:
            raise InstallerError(f"installed MSI file size differs from manifest: {relative}")
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != entry["sha256"].lower():
            raise InstallerError(f"installed MSI file bytes differ from manifest: {relative}")


def require_disposable(environ: dict[str, str], system: str) -> None:
    required = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
                "RUNNER_OS": "Windows", "SMOOTHCAST_TEST_CONTEXT": "1"}
    if system != "Windows" or any(environ.get(k) != v for k, v in required.items()):
        raise InstallerError("MSI mutation allowed only on a disposable hosted Windows CI worker")


def runtime_environment(environ: dict[str, str], windows: Path) -> dict[str, str]:
    # No inherited Python, MSYS2, GTK, GI, GStreamer or FFmpeg developer paths.
    safe = {k: v for k, v in environ.items() if k.upper() in {
        "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "TEMP", "TMP",
        "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "USERNAME",
        "HOMEDRIVE", "HOMEPATH", "SMOOTHCAST_TEST_CONTEXT",
        "GITHUB_ACTIONS", "RUNNER_ENVIRONMENT",  # packaged_cast.py opens the app only on a hosted machine
    }}
    safe["PATH"] = os.pathsep.join((str(windows / "System32"), str(windows)))
    return safe


def version_line(output: str) -> str:
    """``SmoothCast vX.Y.Z`` from a bundle's ``--version``; empty if it names no commit."""
    base, found = re.subn(r"\+g[0-9a-f]{12}\Z", "", output.strip())
    return base if found else ""


def cli_check(cli: Path, args: list[str], expected: str, env: dict[str, str],
              cwd: Path) -> None:
    result = subprocess.run([str(cli), *args], cwd=cwd, env=env,
                            stdin=subprocess.DEVNULL, capture_output=True,
                            text=True, errors="replace", timeout=60, check=False)
    output = version_line(result.stdout) if args == ["--version"] else result.stdout.strip()
    if result.returncode or (expected and output != expected):
        raise InstallerError(f"installed CLI {args[0]} failed ({result.returncode})")


def check_installed_package(cli: Path, version: str, env: dict[str, str],
                            cwd: Path, source_root: Path = ROOT) -> None:
    """Verify the installed product against the checked-out source, not itself."""
    try:
        check_project_legal(cli, source_root)
        icon = source_root / "src" / "smoothcast_assets" / "local.cast-control.png"
        expected = hashlib.sha256(icon.read_bytes()).hexdigest()
    except (RuntimeError, OSError) as exc:
        raise InstallerError(f"installed legal files or source artwork invalid: {exc}") from exc
    cli_check(cli, ["--version"], "SmoothCast v" + version, env, cwd)
    cli_check(cli, ["--_smoothcast-package-check"], expected, env, cwd)


def _media_selftest(cli: Path, env: dict[str, str], cwd: Path) -> tuple[int, dict, str]:
    result = subprocess.run([str(cli), "--_smoothcast-media-selftest"], cwd=cwd, env=env,
                            stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=300, check=False)
    try:
        report = json.loads(result.stdout)
        report["media"]["tools"]["ffmpeg"]["found"]
    except (ValueError, KeyError, TypeError):
        raise InstallerError(f"installed media self-test gave no report ({result.returncode}): "
                             f"{(result.stderr or result.stdout)[-1500:]}") from None
    return result.returncode, report, result.stderr[-1500:]


def check_installed_media(cli: Path, env: dict[str, str], cwd: Path) -> dict:
    """The installed app must check and convert a film with only its own FFmpeg (#530)."""
    if any(shutil.which(name, path=env["PATH"]) for name in ("ffmpeg", "ffprobe", "ffplay")):
        raise InstallerError("another FFmpeg is on PATH; the self-test would prove nothing")
    code, report, errors = _media_selftest(cli, env, cwd)
    if code or report.get("ok") is not True or report["media"].get("strict") is not True:
        raise InstallerError(f"installed media self-test failed ({code}): {json.dumps(report)} {errors}")
    return report


def check_installed_cast(program: Path, env: dict[str, str], cwd: Path) -> None:
    """The installed app must deliver a film to a fake receiver, then open, reopen and quit (#10484)."""
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / "ci" / "packaged_cast.py"), str(program)],
                            cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=420, check=False)
    if result.returncode:
        raise InstallerError(f"installed app did not cast ({result.returncode}): {(result.stderr or result.stdout)[-6000:]}")


def check_missing_media_is_reported(cli: Path, env: dict[str, str], cwd: Path) -> None:
    """Remove one installed tool; the app must name it, not use a working copy on PATH."""
    decoy = cwd / "other ffmpeg"
    decoy.mkdir()
    installed = cli.parent / "ffmpeg" / "ffprobe.exe"
    shutil.move(installed, decoy / installed.name)
    code, report, _errors = _media_selftest(
        cli, {**env, "PATH": os.pathsep.join((str(decoy), env["PATH"]))}, cwd)
    problems = {name: tool.get("problem") for name, tool in report["media"]["tools"].items()}
    if code != 1 or problems != {"ffmpeg": None, "ffprobe": "missing", "ffplay": None}:
        raise InstallerError(f"a missing ffprobe was not reported ({code}): {problems}")


def _keep_logs(source: Path, destination: Path) -> None:
    """Keep msiexec logs and print the lines that explain a failure (UTF-16 or ANSI)."""
    for log in source.glob("*.log"):
        try:
            shutil.copy2(log, destination / log.name)
            raw = log.read_bytes()
            text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", "replace")
            lines = text.splitlines()
            hits = [i for i, line in enumerate(lines) if "Return value 3" in line or "Error " in line]
            for i in hits[:6]:
                print(f"--- {log.name} ---\n" + "\n".join(lines[max(0, i - 6):i + 2]), file=sys.stderr)
        except OSError:
            pass


# Seconds. A normal run takes about 80 in all; the workflow step allows 16 minutes.
INSTALLER, CHECKS, MEDIA, FILM, TOTAL = 240, 120, 200, 300, 780


def smoke(directory: Path, report: Path) -> None:
    steps: dict[str, str] = {"preflight": "pending", "payload_parity": "pending",
                             "media": "pending", "cast": "pending", "missing_media_reported": "pending"}
    evidence: dict[str, object] = {
        "source_commit": source_commit(os.environ) or None, "version": None,
        "sha256": None, "os": platform.version(),
        "target": "separate github-hosted Windows worker; sanitised CLI PATH",
        "upgrade": "untested", "physical_gui_cast": "untested",
        "offline_vm": "untested", "steps": steps,
    }
    report.parent.mkdir(parents=True, exist_ok=True)

    def save() -> None:
        report.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")

    def stage_failed(stage: str) -> None:
        """Record the failure at once: the check may be ended before it can clean up."""
        evidence.update(result="fail", failed_stage=stage)
        save()

    stages = stage_watchdog.Stages(report, total=TOTAL, failed=stage_failed)
    try:
        with stages.stage("check the candidate", CHECKS):
            require_disposable(dict(os.environ), platform.system())
            msi, digest, version = candidate_from(directory)
            evidence["version"] = version
            evidence["sha256"] = digest
            manifest = _verified_payload_manifest(directory, version)
        steps["preflight"] = "pass"
        steps["payload_parity"] = "pending"
        windows = Path(os.environ["SystemRoot"]).resolve(strict=True)
        executable = windows / "System32" / "msiexec.exe"
        install = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "smoothcast"
        shortcut = (Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" /
                    "Start Menu" / "Programs" / "SmoothCast" / "SmoothCast.lnk")
        if install.exists() or shortcut.exists() or install.is_symlink():
            raise InstallerError("existing SmoothCast installation; target is not clean")
        if not executable.is_file():
            raise InstallerError("trusted system msiexec missing")
        env = runtime_environment(dict(os.environ), windows)
        with tempfile.TemporaryDirectory(prefix="SmoothCast MSI smoke ") as temp:
            root = Path(temp)
            cli = install / "SmoothCastCLI.exe"
            gui = install / "SmoothCast.exe"
            try:
                for operation in ("install", "repair", "uninstall"):
                    # Reverify bytes immediately before every operation.
                    with stages.stage(operation, INSTALLER):
                        verify_candidate(msi, digest)
                        run_installer(installer_command(executable, operation, msi,
                                                        root / (operation + ".log")), timeout=300)
                    if operation == "uninstall":
                        if install.exists() or shortcut.exists():
                            raise InstallerError("MSI uninstall left app-owned installation or shortcut")
                    else:
                        if not all(p.is_file() for p in (cli, gui, shortcut)):
                            raise InstallerError("installed executable or Start Menu shortcut missing")
                        with stages.stage(f"check the files after {operation}", CHECKS):
                            check_installed_payload(install, manifest)
                            steps["payload_parity"] = "pass"
                            check_installed_package(cli, version, env, root)
                        with stages.stage(f"convert a film after {operation}", MEDIA):
                            evidence["media"] = check_installed_media(cli, env, root)
                        steps["media"] = "pass"
                        current = hashlib.sha256(cli.read_bytes()).hexdigest()
                        if operation == "install":
                            with stages.stage("cast a film", FILM):
                                check_installed_cast(install / "SmoothCast.exe", env, root)
                            steps["cast"] = "pass"
                            original = current
                            with stages.stage("report a missing tool", MEDIA):
                                check_missing_media_is_reported(cli, env, root)
                            steps["missing_media_reported"] = "pass"
                            cli.unlink()
                            (install / "_internal" / "legal" / "LICENSE").unlink()
                        elif current != original:
                            raise InstallerError("repair did not restore original CLI bytes")
                    steps[operation] = "pass"
            except FAILURES:
                _keep_logs(root, report.parent)
                raise
    except FAILURES:
        if steps["preflight"] == "pending":
            steps["preflight"] = "fail"
        evidence["result"] = "fail"
        raise
    else:
        evidence["result"] = "pass"
    finally:
        save()
        stages.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--disposable-ci", action="store_true", required=True)
    args = parser.parse_args()
    try:
        smoke(args.candidate_dir, args.report)
    except FAILURES as exc:
        print(f"MSI lifecycle failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
