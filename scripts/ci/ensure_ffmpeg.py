#!/usr/bin/env python3
"""Provision and verify FFmpeg/ffprobe on GitHub CI runners.

Primary path uses the signed official Ubuntu archive; bounded fallback uses
the runner's configured mirrors. macOS/Windows use their native runner package
managers only if needed. Never skip actual decoder/caption tests.
No external Python dependencies. Injectable functions support offline tests.
"""
from __future__ import annotations

from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Callable

# Keep within media-integration job's 15 minute overall budget.
ARCHIVE_UPDATE_SECONDS = 90
ARCHIVE_INSTALL_SECONDS = 360
RUNNER_MIRROR_SECONDS = 180
RUNNER_UPDATE_SECONDS = 120


def ubuntu_codename(release: dict[str, str] | None = None) -> str:
    if release is None:
        release = platform.freedesktop_os_release()
    codename = release.get("VERSION_CODENAME", "")
    if not re.fullmatch(r"[a-z][a-z0-9]{2,19}", codename):
        raise RuntimeError("Cannot identify the Ubuntu release for signed FFmpeg packages")
    if release.get("ID") != "ubuntu":
        raise RuntimeError("This FFmpeg CI installer only supports Ubuntu runners")
    return codename


def official_sources(codename: str) -> str:
    """APT retains Ubuntu's signed archive verification, not remote scripts."""
    if not re.fullmatch(r"[a-z][a-z0-9]{2,19}", codename):
        raise ValueError("Invalid Ubuntu codename")
    key = "/usr/share/keyrings/ubuntu-archive-keyring.gpg"
    return (
        f"deb [signed-by={key}] https://archive.ubuntu.com/ubuntu/ "
        f"{codename} main restricted universe multiverse\n"
        f"deb [signed-by={key}] https://archive.ubuntu.com/ubuntu/ "
        f"{codename}-updates main restricted universe multiverse\n"
        f"deb [signed-by={key}] https://security.ubuntu.com/ubuntu/ "
        f"{codename}-security main restricted universe multiverse\n"
    )


def ensure_ffmpeg(
    *, which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    release: dict[str, str] | None = None,
) -> str:
    if which("ffmpeg") and which("ffprobe"):
        print("FFmpeg/ffprobe already installed; using runner binaries.", flush=True)
        return "preinstalled"

    codename = ubuntu_codename(release)
    with tempfile.TemporaryDirectory(prefix="smoothcast-ffmpeg-ci-") as tempdir:
        directory = Path(tempdir)
        # APT can use unprivileged _apt workers; allow them to traverse
        # this directory while preserving the temporary source's integrity.
        directory.chmod(0o755)
        sources = directory / "ubuntu.list"
        sources.write_text(official_sources(codename), encoding="utf-8")
        sources.chmod(0o644)
        selection = [
            "-o", f"Dir::Etc::sourcelist={sources}",
            "-o", "Dir::Etc::sourceparts=-",
            "-o", "Acquire::Retries=1",
            "-o", "Acquire::https::Timeout=25",
        ]
        try:
            print("Using official signed Ubuntu archive for FFmpeg.", flush=True)
            run(["sudo", "timeout", str(ARCHIVE_UPDATE_SECONDS),
                 "apt-get", *selection, "update"], check=True)
            run(["sudo", "timeout", str(ARCHIVE_INSTALL_SECONDS),
                 "apt-get", *selection, "install", "-y",
                 "--no-install-recommends", "ffmpeg"], check=True)
            chosen = "official-archive"
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
            print(
                f"::warning::Official archive unavailable ({exc}); "
                "retrying with runner apt mirrors.", flush=True,
            )
            # The runner image's cached indices can refer to superseded
            # packages (404). Refresh the signed configured mirrors before
            # installing; an unsuccessful refresh is not valid evidence.
            mirror_options = ["-o", "Acquire::Retries=0",
                              "-o", "Acquire::http::Timeout=20",
                              "-o", "Acquire::https::Timeout=20"]
            run(["sudo", "timeout", str(RUNNER_UPDATE_SECONDS),
                 "apt-get", *mirror_options, "-o", "APT::Update::Error-Mode=any",
                 "update"], check=True)
            run(["sudo", "timeout", str(RUNNER_MIRROR_SECONDS),
                 "apt-get", *mirror_options,
                 "install", "-y", "--no-install-recommends", "ffmpeg"],
                check=True)
            chosen = "runner-mirror"

    # A command returning zero isn't enough: both executables must resolve.
    if not which("ffmpeg") or not which("ffprobe"):
        raise RuntimeError("FFmpeg package installation did not provide ffmpeg and ffprobe")
    print(f"Installed FFmpeg via {chosen}.", flush=True)
    return chosen


def ensure_host_ffmpeg(
    *, system: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> str:
    """Provision the hosted CI runner, not the customer's installation.

    Keep already-installed tools; use the runner's native package manager only
    when one is missing. A partial install or non-executable tool is a red
    preflight, never a skipped media test.
    """
    system = system or platform.system()
    if system == "Linux":
        method = ensure_ffmpeg(which=which, run=run)
    elif which("ffmpeg") and which("ffprobe"):
        method = "preinstalled"
    else:
        commands = {
            "Darwin": ["brew", "install", "ffmpeg"],
            "Windows": ["choco", "install", "ffmpeg", "--yes", "--no-progress",
                        "--execution-timeout=300"],
        }
        command = commands.get(system)
        if command is None:
            raise RuntimeError(f"Unsupported CI platform for FFmpeg: {system}")
        manager = which(command[0])
        if not manager:
            raise RuntimeError(f"Missing CI package manager: {command[0]}")
        run([manager, *command[1:]], check=True, timeout=360)
        method = command[0]
    for name in ("ffmpeg", "ffprobe"):
        executable = which(name)
        if not executable:
            raise RuntimeError(f"{name} missing from CI PATH after {method}")
        run([executable, "-version"], check=True, timeout=15)
    return method


if __name__ == "__main__":
    try:
        ensure_host_ffmpeg()
    except (RuntimeError, OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        print(f"::error::FFmpeg CI installation failed: {exc}", file=sys.stderr)
        sys.exit(1)
