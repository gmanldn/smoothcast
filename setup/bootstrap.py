"""SmoothCast installer: Python 3.10+ and operating-system built-ins only.

FFmpeg must be installed through the platform's package manager. Never report
installation success when the CLI or isolated runtime is missing. The retired
native interface is not a provisioning option.

This is a bootstrapper, not a guarantee of cross-platform feature parity.
"""
from __future__ import annotations

import argparse
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

import native_runtime
import install_location
import auto_update
import install_summary

ROOT = Path(__file__).resolve().parents[1]
VENV = ROOT / ".venv"
# Only managed_probe asks this, to judge a GTK-era generation kept for rollback.
GUI_CHECK = (
    "import gi; gi.require_version('Gtk','4.0'); "
    "gi.require_version('Adw','1'); "
    "from gi.repository import Gtk, Adw"
)
CAST_DEPENDENCIES_CHECK = (
    "import importlib.metadata as m,re,sys; "
    "v=m.version('catt'); "
    "c=re.fullmatch(r'(\\d+)\\.(\\d+)(?:\\.\\d+)?'"
    "r'(?:\\.post\\d+)?(?:\\+[A-Za-z0-9.]+)?',v); "
    "p=m.version('PyChromecast'); "
    "pc=re.fullmatch(r'(\\d+)\\.(\\d+)\\.(\\d+)'"
    "r'(?:\\.post\\d+)?(?:\\+[A-Za-z0-9.]+)?',p); "
    "pv=tuple(map(int,pc.groups())) if pc else (); "
    "sys.exit(0 if c and (0,12) <= (int(c[1]),int(c[2])) < (0,14) "
    "and pc and (13,1,0) <= pv < (15,0,0) else 1)"
)
# pip dependencies installed into the isolated runtime. Keep in sync with the
# `dependencies` list in pyproject.toml; the project itself is installed in
# editable mode alongside these, and there is no separate requirements file.
PIP_PACKAGES = ("catt>=0.12,<0.14", "PyChromecast>=13.1.0,<15",
                "psutil>=5.9,<8", "zeroconf>=0.132,<1", "segno>=1.6,<2", "dbus-fast>=2,<6; sys_platform == 'linux'")
# The project itself must be installed: a venv may have catt from an unrelated app
# but still lack SmoothCast or its other runtime dependencies. pip enforces version ranges.
PROJECT_DEPENDENCIES_CHECK = (
    "import importlib.metadata as m,sys; import psutil,zeroconf,segno; "
    "__import__('dbus_fast') if sys.platform == 'linux' else None; "
    "p=m.version('psutil').split('.'); z=m.version('zeroconf').split('.'); "
    "s=m.version('segno').split('.'); v=m.version('smoothcast'); "
    "sys.exit(0 if (5,9) <= tuple(map(int,p[:2])) < (8,0) "
    "and (0,132) <= tuple(map(int,z[:2])) < (1,0) and (1,6) <= tuple(map(int,s[:2])) < (2,0) and v else 1)"
)
# A compromised or corrupt release asset must never exhaust the local disk.
MAX_MSYS2_DOWNLOAD_BYTES = 1024 * 1024 * 1024
# The release and its installer's SHA-256, for when GitHub does not say which is newest.
PINNED_MSYS2 = ("2026-12-16", "1d2718a8800fc9d4c8a366118d45ff522d642021b41b47874cdd62fe436886e1")
# Reviewed immutable Homebrew installer (2026-11-18); update commit and digest
# together only after reviewing the new upstream script. Never execute HEAD.
HOMEBREW_INSTALL_COMMIT = "eaa2af62ca1d5349c9743f82b1b0c4e5d365fb2d"
HOMEBREW_INSTALL_SHA256 = "8fd2f1a5287a7c2e3d7362924c677edcc04c5a0e16448c77132d056bc88cf1ed"
HOMEBREW_INSTALL_MAX_BYTES = 256 * 1024
HOMEBREW_INSTALL_URL = (
    "https://raw.githubusercontent.com/Homebrew/install/"
    f"{HOMEBREW_INSTALL_COMMIT}/install.sh"
)

WINDOWS_PACKAGES = (
    "mingw-w64-ucrt-x86_64-python",
    "mingw-w64-ucrt-x86_64-python-pip",
    # UCRT64 cannot assume python.org binary wheels are ABI-compatible.
    "mingw-w64-ucrt-x86_64-python-psutil",
    "mingw-w64-ucrt-x86_64-python-zeroconf",
    "mingw-w64-ucrt-x86_64-ffmpeg",
    "mingw-w64-ucrt-x86_64-gcc",  # pip may build pure/native dependencies
)
_MACOS_CORE = ("python", "ffmpeg")
LINUX_CORE_PACKAGES = {
    "apt-get": ("python3-venv", "ffmpeg"),
    "dnf": ("python3-pip", "ffmpeg-free"),
    "pacman": ("ffmpeg",),
}
LINUX_PACKAGES = LINUX_CORE_PACKAGES  # compatibility name; only web runtime packages


class SetupError(RuntimeError):
    """Expected installer failure; retain the rollback and CLI error contract."""


def windows_packages(env: dict[str, str] | None = None) -> tuple[str, ...]:
    """Native Windows dependencies for the web-only runtime."""
    return WINDOWS_PACKAGES


def macos_packages(env: dict[str, str] | None = None) -> tuple[str, ...]:
    """Native macOS dependencies for the web-only runtime."""
    return _MACOS_CORE


def venv_site_flags(env: dict[str, str] | None = None) -> list[str]:
    """Never create a venv with access to system-site packages."""
    return []


def linux_packages(manager: str) -> tuple[str, ...]:
    return LINUX_CORE_PACKAGES[manager]


def say(message: str) -> None:
    print(f"[SmoothCast setup] {message}", flush=True)


def checked_run(command: list[str], *, env: dict[str, str] | None = None,
                timeout: int = 1800) -> None:
    say("Running: " + " ".join(map(str, command)))
    try:
        subprocess.run(list(map(str, command)), env=env, check=True, timeout=timeout)
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise SetupError(f"Command failed: {exc}") from exc


def works(python: Path | str, code: str, *, env: dict[str, str] | None = None) -> bool:
    try:
        result = subprocess.run(
            [str(python), "-c", code], env=env, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=20, check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def python_ok(python: Path | str) -> bool:
    return works(python, "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)")


def manager_for_linux(which=shutil.which) -> str | None:
    for manager in ("apt-get", "dnf", "pacman"):
        if which(manager):
            return manager
    return None


def privileged(command: list[str]) -> list[str]:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return command
    if shutil.which("sudo"):
        return ["sudo", *command]
    raise SetupError("System package installation needs sudo (or a root shell).")


def venv_python(venv: Path = VENV) -> Path:
    candidates = [venv / "bin" / "python", venv / "Scripts" / "python.exe",
                  venv / "bin" / "python.exe"]
    return next((p for p in candidates if p.is_file()), candidates[0])


# A busy node (load 40+) can take seconds to exec ffmpeg; a probe is not a performance test.
PROBE_TIMEOUT_S = 20


def check_tools(env: dict[str, str] | None = None) -> list[str]:
    """Verify the actual media executables, not only names on PATH.

    Loader failures, nonzero exits and hangs have previously passed a PATH
    lookup, causing the app to fail later while playing a film.
    """
    path = None if env is None else env.get("PATH")
    failures: list[str] = []
    for tool in ("ffmpeg", "ffprobe", "ffplay"):
        executable = shutil.which(tool, path=path)
        if not executable:
            failures.append(tool + " (missing)")
            continue
        try:
            result = subprocess.run(
                [executable, "-version"], stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE if tool == "ffmpeg" else subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, env=env, timeout=PROBE_TIMEOUT_S, check=False,
            )
        except subprocess.TimeoutExpired:
            failures.append(tool + " (version probe timed out)")
        except OSError:
            failures.append(tool + " (failed to start; check loader/runtime)")
        else:
            if result.returncode != 0:
                failures.append(f"{tool} (version probe exited {result.returncode})")
            elif tool == "ffmpeg" and result.stdout:
                version = result.stdout.decode("utf-8", "replace") if isinstance(
                    result.stdout, bytes) else str(result.stdout)
                match = re.search(r"(?m)^ffmpeg version (?:n)?(\d+)", version)
                if match and int(match.group(1)) < 5:
                    failures.append(f"ffmpeg {match.group(1)} (requires >=5.0)")
                elif not match:
                    failures.append("ffmpeg (unrecognised version; requires >=5.0)")
    return failures


def venv_supported(python: Path | str) -> bool:
    """Exercise venv+ensurepip in disposable storage, without installing.

    Debian can import the venv module yet fail to create an environment
    because python3-venv/ensurepip is absent. --help would miss that failure.
    """
    try:
        with tempfile.TemporaryDirectory(prefix="smoothcast-venv-probe-") as temp:
            target = Path(temp) / "probe"
            result = subprocess.run(
                [str(python), "-m", "venv", *venv_site_flags(), str(target)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=30, check=False,
            )
            return result.returncode == 0 and (target / "pyvenv.cfg").is_file()
    except (OSError, subprocess.TimeoutExpired):
        return False


def pick_runtime(candidates: list[Path | str], *,
                 env: dict[str, str] | None = None) -> Path:
    for candidate in candidates:
        if python_ok(candidate):
            return Path(candidate)
    raise SetupError(
        "No usable Python 3.10+ interpreter was found after installing native "
        "packages."
    )


def install_linux(*, check: bool = False) -> tuple[Path, dict[str, str]]:
    candidates = [Path("/usr/bin/python3"), Path(sys.executable)]
    missing = check_tools()
    ready = next((p for p in candidates if python_ok(p)), None)
    manager = manager_for_linux()
    installed = venv_python()
    # A repair can reuse this runtime. Probe venv creation only if setup may
    # need to build a replacement, since ensurepip is slow on a busy host.
    venv_ready = bool(ready) and (
        manager != "apt-get"
        or (installed.is_file() and python_ok(installed))
        or venv_supported(ready)
    )
    if check:
        if not ready or missing or not venv_ready:
            raise SetupError(
                f"Linux prerequisites missing: python={not bool(ready)}"
                ", "
                f"tools={', '.join(missing) or 'none'}, "
                f"venv/ensurepip={not venv_ready} "
                "(on Debian/Ubuntu install python3-venv)"
            )
        return Path(ready), dict(os.environ)
    if not ready or missing or not venv_ready:
        if not manager:
            raise SetupError(
                "Unsupported Linux package manager; supported: apt-get, dnf, pacman."
            )
        command = [manager, "install"]
        if manager == "apt-get":
            command += ["-y"]
        elif manager == "dnf":
            command += ["-y"]
        elif manager == "pacman":
            command = [manager, "-S", "--needed", "--noconfirm"]
        command += list(linux_packages(manager))
        checked_run(privileged(command))
    return pick_runtime(candidates), dict(os.environ)


def find_brew() -> str | None:
    return (shutil.which("brew") or next(
        (str(p) for p in (Path("/opt/homebrew/bin/brew"),
                          Path("/usr/local/bin/brew")) if p.exists()), None
    ))


def download_verified_homebrew() -> bytes:
    """Download a pinned Homebrew installer with bounded size and SHA-256.

    Returns verified bytes; never writes or executes untrusted partial data.
    Offline tests replace urlopen, and a failed check never reaches Bash.
    """
    request = urllib.request.Request(
        HOMEBREW_INSTALL_URL, headers={"User-Agent": "SmoothCast-bootstrap"},
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            script = response.read(HOMEBREW_INSTALL_MAX_BYTES + 1)
    except (OSError, ValueError) as exc:
        raise SetupError(f"Homebrew installer download failed: {exc}") from exc
    if not script or len(script) > HOMEBREW_INSTALL_MAX_BYTES:
        raise SetupError("Homebrew installer is empty or exceeds safe download size")
    if hashlib.sha256(script).hexdigest() != HOMEBREW_INSTALL_SHA256:
        raise SetupError("Homebrew installer SHA-256 mismatch; refusing execution")
    if not script.startswith(b"#!/bin/bash\n"):
        raise SetupError("Verified Homebrew installer lacks the expected Bash header")
    return script


def install_macos(*, check: bool = False) -> tuple[Path, dict[str, str]]:
    brew = find_brew()
    if not brew and not check:
        # Never pipe mutable network content into Bash. Download, bound,
        # compare against the reviewed SHA-256 and only then invoke a file.
        say("Homebrew is absent; downloading checksum-verified pinned installer.")
        verified_script = download_verified_homebrew()
        with tempfile.TemporaryDirectory(prefix="smoothcast-homebrew-") as directory:
            script = Path(directory) / "install.sh"
            script.write_bytes(verified_script)
            install_env = dict(os.environ)
            install_env["NONINTERACTIVE"] = "1"
            checked_run(["/bin/bash", str(script)], env=install_env)
        brew = find_brew()
    if not brew:
        raise SetupError("Homebrew not found. Install it from https://brew.sh/.")
    try:
        prefix = subprocess.check_output(
            [brew, "--prefix"], text=True, timeout=30,
        ).strip()
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise SetupError(f"Homebrew is not usable: {exc}") from exc
    env = dict(os.environ)
    env["SMOOTHCAST_NATIVE_PREFIX"] = str(Path(prefix).resolve())
    env["PATH"] = os.pathsep.join((str(Path(prefix) / "bin"),
                                    str(Path(prefix) / "sbin"), env.get("PATH", "")))
    candidates = [Path(prefix) / "bin" / "python3", Path(sys.executable)]
    missing = check_tools(env)
    good = next((p for p in candidates if python_ok(p)), None)
    if not check and (good is None or missing):
        checked_run([brew, "install", *macos_packages()], env=env)
    if check and (good is None or missing):
        raise SetupError(f"macOS prerequisites missing: python={not bool(good)}, "
                         f"tools={', '.join(missing) or 'none'}")
    return pick_runtime(candidates, env=env), env


def msys2_root() -> Path:
    custom = os.environ.get("MSYS2_ROOT")
    if custom:
        return Path(custom)
    # Repair/check launched from Explorer must not forget a non-default
    # runtime chosen during installation.
    try:
        record = native_runtime.load(VENV, target="windows")
    except RuntimeError as exc:
        raise SetupError(
            f"{exc} Set MSYS2_ROOT to the intended runtime for explicit repair."
        ) from exc
    if record is not None:
        return Path(str(record["prefix"]))
    return Path(os.environ.get("SystemDrive", "C:") + "\\msys64")


def newest_msys2_assets(releases: list[dict]) -> tuple[dict, dict]:
    """The installer and its checksum file from the newest dated MSYS2 release.

    GitHub's "latest" can be the rolling nightly build, which has no fixed version and no
    checksum file. Dated releases name their installer after their own date.
    """
    dated = sorted((r for r in releases if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(r.get("tag_name", "")))
                    and not r.get("draft") and not r.get("prerelease")),
                   key=lambda r: r["tag_name"], reverse=True)
    for release in dated:
        name = f"msys2-x86_64-{release['tag_name'].replace('-', '')}.exe"
        named = {a.get("name"): a for a in release["assets"]}
        if name in named and name + ".sha256" in named:  # a release still being uploaded lacks one
            return named[name], named[name + ".sha256"]
    raise SetupError("Could not identify the official MSYS2 installer.")


def fetched(read, *, pauses=(1, 3, 9)):
    """``read()``, tried again after a lost connection; a refusal such as 403 or 404 is an answer."""
    for pause in (*pauses, None):
        try:
            return read()
        except OSError as exc:
            if pause is None or (isinstance(exc, urllib.error.HTTPError) and exc.code < 500 and exc.code != 429):
                raise
            say(f"Connection problem ({exc}); trying again in {pause} s.")
            time.sleep(pause)


def newest_msys2() -> tuple[str, str, str] | None:
    """The newest dated installer's name, address and checksum address, or None without a usable answer.

    GitHub answers only a limited number of these questions an hour from one internet address,
    so the answer may not be needed for an installation (#10812).
    """
    api = "https://api.github.com/repos/msys2/msys2-installer/releases?per_page=30"
    request = urllib.request.Request(api, headers={"Accept": "application/vnd.github+json",
                                                   "User-Agent": "SmoothCast-bootstrap"})
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            binary, checksum = newest_msys2_assets(json.load(response))
        return binary["name"], binary["browser_download_url"], checksum["browser_download_url"]
    except (SetupError, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        say(f"GitHub did not say which MSYS2 is newest ({exc}); using the known version {PINNED_MSYS2[0]}.")
        return None


def published_checksum(url: str) -> str:
    with urllib.request.urlopen(url, timeout=45) as r:
        expected = r.read(4096).decode("ascii").strip().split()[0].lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise SetupError("Invalid checksum published for MSYS2 installer.")
    return expected


def download_verified_msys2() -> Path:
    """Fetch the newest dated official installer, or the pinned one, and check its SHA-256."""
    try:
        if found := newest_msys2():
            name, url, checksum = found
            expected = fetched(lambda: published_checksum(checksum))
        else:
            tag, expected = PINNED_MSYS2
            name = f"msys2-x86_64-{tag.replace('-', '')}.exe"
            url = f"https://github.com/msys2/msys2-installer/releases/download/{tag}/{name}"
        return fetched(lambda: download_checked(url, name, expected))
    except OSError as exc:
        raise SetupError("MSYS2 could not be downloaded: check your internet connection, or install MSYS2 from "
                         f"https://www.msys2.org yourself, then run setup again ({exc}).") from exc
    except (ValueError, IndexError) as exc:
        # A malformed checksum must surface as a setup failure, not a traceback.
        raise SetupError(f"MSYS2 download/verification failed: {exc}") from exc


def download_checked(url: str, name: str, expected: str) -> Path:
    # Each caller gets a private, randomly named directory, avoiding
    # same-name races and symlink attacks in the shared OS temp folder.
    directory = Path(tempfile.mkdtemp(prefix="smoothcast-msys2-"))
    destination = directory / name
    try:
        digest = hashlib.sha256()
        size = 0
        with urllib.request.urlopen(url, timeout=60) as r, \
             destination.open("xb") as out:
            while chunk := r.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_MSYS2_DOWNLOAD_BYTES:
                    raise SetupError("MSYS2 installer exceeds safe download size limit.")
                out.write(chunk)
                digest.update(chunk)
        if digest.hexdigest() != expected:
            raise SetupError("MSYS2 installer SHA-256 mismatch; aborting.")
        return destination
    except BaseException:
        # Includes network failure, invalid checksum and Ctrl+C: never
        # retain or execute a partial/unverified installer payload.
        shutil.rmtree(directory, ignore_errors=True)
        raise


def windows_env(root: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join(
        (str(root / "ucrt64" / "bin"), str(root / "usr" / "bin"),
         env.get("PATH", "")),
    )
    env["MSYSTEM"] = "UCRT64"
    env["MSYS2_ROOT"] = str(root.resolve())
    # A stale desktop environment must not reintroduce GI into this runtime.
    env.pop("PYGI_DLL_PATH", None)
    env.pop("GI_TYPELIB_PATH", None)
    env["XDG_DATA_DIRS"] = os.pathsep.join(
        (str(root / "ucrt64" / "share"), env.get("XDG_DATA_DIRS", "")),
    )
    return env


def windows_packages_ready(root: Path, env: dict[str, str]) -> bool:
    """Query the local package database; no upgrades, downloads or shell profiles."""
    shell = root / "usr" / "bin" / "bash.exe"
    if not shell.is_file():
        return False
    try:
        result = subprocess.run(
            [str(shell), "--noprofile", "--norc", "-c",
             "pacman -Q " + " ".join(windows_packages())],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=20, check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def install_windows(*, check: bool = False) -> tuple[Path, dict[str, str]]:
    root = msys2_root()
    native_python = root / "ucrt64" / "bin" / "python.exe"
    env = windows_env(root)
    ready = python_ok(native_python)
    packages_ready = windows_packages_ready(root, env)
    missing = check_tools(env)
    if check:
        if not ready or not packages_ready or missing:
            raise SetupError(f"Windows UCRT64 prerequisites missing: "
                             f"python={not ready}, native packages={not packages_ready}, "
                             f"tools={', '.join(missing) or 'none'}")
        return native_python, env
    if not (root / "usr" / "bin" / "bash.exe").is_file():
        say("MSYS2 is missing: downloading the official checksum-verified installer.")
        installer = download_verified_msys2()
        try:
            checked_run([str(installer), "in", "--confirm-command",
                         "--accept-messages", "--root", root.as_posix()],
                        timeout=1800)
        finally:
            # Only remove the newly created private staging directory, never
            # a global temp path or the actual MSYS2 installation tree.
            if installer.parent.name.startswith("smoothcast-msys2-"):
                shutil.rmtree(installer.parent, ignore_errors=True)
            else:
                installer.unlink(missing_ok=True)
    shell = root / "usr" / "bin" / "bash.exe"
    if not shell.is_file():
        raise SetupError("MSYS2 installation incomplete: bash.exe is missing.")
    if not ready or not packages_ready or missing:
        # Updating MSYS2 is essential for its package trust database. Run a
        # second pass because first-time updates may replace the pacman binary.
        update = ["pacman", "-Syuu", "--noconfirm"]
        for _ in range(2):
            checked_run([str(shell), "-lc", " ".join(update)], env=env, timeout=1800)
        checked_run([
            str(shell), "-lc",
            "pacman -S --needed --noconfirm " + " ".join(windows_packages()),
        ], env=env, timeout=1800)
    if not windows_packages_ready(root, env):
        raise SetupError("Windows UCRT64 package installation incomplete; rerun setup.")
    return pick_runtime([native_python], env=env), env


def install_link_tools(target: str, env: dict[str, str], *, check: bool = False) -> None:
    """Optional native package installation; never enables guest acquisition.

    Use the same trusted OS package repositories as the normal setup. The
    check path only probes executable versions and cannot install anything.
    """
    def missing_tools() -> list[str]:
        failures = []
        for tool in ("yt-dlp", "aria2c"):
            executable = shutil.which(tool, path=env.get("PATH"))
            if executable is None:
                failures.append(tool + " (missing)")
                continue
            try:
                result = subprocess.run(
                    [executable, "--version"], env=env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=5, check=False)
            except (OSError, subprocess.TimeoutExpired):
                failures.append(tool + " (version probe failed)")
            else:
                if result.returncode:
                    failures.append(tool + " (version probe failed)")
        return failures

    missing = missing_tools()
    if missing and not check:
        if target == "linux":
            manager = manager_for_linux()
            if manager not in LINUX_PACKAGES:
                raise SetupError("No supported Linux package manager for optional link tools.")
            command = ([manager, "-S", "--needed", "--noconfirm"] if manager == "pacman"
                       else [manager, "install", "-y"])
            checked_run(privileged([*command, "yt-dlp", "aria2"]), env=env)
        elif target == "macos":
            brew = find_brew()
            if not brew:
                raise SetupError("Homebrew is required to install optional link tools.")
            checked_run([brew, "install", "yt-dlp", "aria2"], env=env)
        elif target == "windows":
            shell = msys2_root() / "usr" / "bin" / "bash.exe"
            if not shell.is_file():
                raise SetupError("MSYS2 is missing; repair the native runtime first.")
            # Do not perform a partial database-only update; normal setup
            # owns the native runtime and trust database.
            checked_run([str(shell), "-lc",
                         "pacman -S --needed --noconfirm "
                         "mingw-w64-ucrt-x86_64-yt-dlp mingw-w64-ucrt-x86_64-aria2"],
                        env=env)
        else:
            raise SetupError("Unsupported link-tools platform.")
        missing = missing_tools()
    if missing:
        raise SetupError("Optional link tools unavailable: " + ", ".join(missing))
    say("Verified yt-dlp and aria2c executables. Guest acquisition remains opt-in; "
        "an owner-configured isolated worker is still required.")


ADMIN_DIRS = ("/usr/sbin", "/sbin")  # Debian keeps nft here, outside a user's PATH


def install_link_search_tools(env: dict[str, str]) -> None:
    """Default Linux search/acquisition engines; peer permission remains explicit.

    The peer isolation packages come second: a distribution without one of them
    still gets search and YouTube. Installing them never selects the peer worker.
    """
    manager = manager_for_linux()
    _install_missing_tools({"yt-dlp": "yt-dlp", "curl": "curl", "bwrap": "bubblewrap",
                            "aria2c": "aria2"}, manager, env)
    _install_missing_tools({"slirp4netns": "slirp4netns", "nft": "nftables",
                            "ip": "iproute" if manager == "dnf" else "iproute2"}, manager, env)


def _install_missing_tools(packages: dict[str, str], manager: str | None, env: dict[str, str]) -> None:
    path = os.pathsep.join((env.get("PATH") or os.defpath, *ADMIN_DIRS))
    missing = [package for command, package in packages.items()
               if not shutil.which(command, path=path)]
    if not missing:
        return
    if manager not in LINUX_PACKAGES:
        raise SetupError("No supported Linux package manager for search tools.")
    command = ([manager, "-S", "--needed", "--noconfirm"] if manager == "pacman"
               else [manager, "install", "-y"])
    checked_run(privileged([*command, *missing]), env=env)
    if any(not shutil.which(tool, path=path) for tool in packages):
        raise SetupError("Search/acquisition tool installation incomplete.")


class _DeferredInterrupt:
    """Defer Ctrl+C until setup reaches a rollback-safe boundary."""

    def __enter__(self):
        self.previous = signal.getsignal(signal.SIGINT)
        self.pending = False
        signal.signal(signal.SIGINT, self._receive)
        return self

    def _receive(self, _signum, _frame):
        self.pending = True

    def checkpoint(self) -> None:
        if self.pending:
            raise KeyboardInterrupt

    def __exit__(self, *_exc):
        signal.signal(signal.SIGINT, self.previous)


# The child finds src through PYTHONPATH, never by editing sys.path (#690).
INSTALL_STATE_INIT = "import install_store; install_store.initialize(record_start=False)"


def initialize_install_state(python: Path | str, env: dict[str, str] | None = None) -> bool:
    """Headless best-effort install-state init as the setup user (#821).

    Needs no media target or network. Failure (for example running as
    root) only warns: first application launch initializes the store anyway.
    """
    try:
        child_env = dict(os.environ if env is None else env)
        child_env["PYTHONPATH"] = str(ROOT / "src")
        result = subprocess.run([str(python), "-c", INSTALL_STATE_INIT],
                                env=child_env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace",
                                timeout=60, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        say(f"Install state not initialized ({exc}); first launch will create it.")
        return False
    if result.returncode:
        detail = (result.stderr or "").strip().splitlines()[-1:] or ["unknown error"]
        say(f"Install state not initialized ({detail[0]}); first launch will create it.")
        return False
    return True


# Importable is not enough: a copy cut off half-way, or one outside the accepted range, sends pip to the compiler.
PSUTIL_CHECK = (
    "import importlib.metadata as m,sys; import psutil; "
    "sys.exit(0 if (5,9) <= tuple(map(int,m.version('psutil').split('.')[:2])) < (8,0) else 1)"
)
# Which build of Python this is, and where its packages live. A compiled package fits only the same build.
PYTHON_BUILD = (
    "import json,sys,sysconfig; print(json.dumps([[sysconfig.get_platform(), *sys.version_info[:2]], "
    "sysconfig.get_path('platlib')]))"
)


def copy_native_psutil(python: Path, installed: Path, env: dict[str, str]) -> bool:
    """Give the Windows venv MSYS2's ready-built psutil, so that pip does not compile it.

    The venv cannot see system packages, and psutil's source does not build against every
    release of the MSYS2 headers. A copy that does not work is removed again: pip then tries.
    """
    if works(installed, PSUTIL_CHECK, env=env):
        return False

    def folders(site: Path) -> list[Path]:
        return [path for path in (site / "psutil", *sorted(site.glob("psutil-*.dist-info"))) if path.is_dir()]

    try:
        (build, source), (wanted, target) = (json.loads(subprocess.run(
            [str(exe), "-c", PYTHON_BUILD], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=60, check=True).stdout) for exe in (python, installed))
        packaged = folders(Path(source))
        if build != wanted or not str(build[0]).startswith("mingw") or len(packaged) != 2:
            return False
        for old in folders(Path(target)):
            shutil.rmtree(old)
        for folder in packaged:
            shutil.copytree(folder, Path(target) / folder.name)
        if works(installed, PSUTIL_CHECK, env=env):
            say("Using MSYS2's ready-built psutil.")
            return True
        for copied in folders(Path(target)):
            shutil.rmtree(copied)
        say("MSYS2's psutil does not work in this environment; pip will install it instead.")
    except (OSError, ValueError, TypeError, LookupError, subprocess.SubprocessError) as exc:
        say(f"MSYS2's psutil could not be copied; pip will install it instead: {exc}")
    return False


def ensure_venv(python: Path, env: dict[str, str], *,
                check: bool = False) -> Path:
    installed = venv_python()
    if check:
        if not installed.is_file():
            raise SetupError("SmoothCast virtual environment is missing.")
        if not works(installed, CAST_DEPENDENCIES_CHECK, env=env) or not works(
                installed, PROJECT_DEPENDENCIES_CHECK, env=env):
            raise SetupError("SmoothCast runtime packages are missing or invalid "
                             "(catt, PyChromecast, psutil, zeroconf, segno, dbus-fast, smoothcast).")
        missing = check_tools(env)
        if missing:
            raise SetupError("Media dependencies are missing: " + ", ".join(missing))
        return installed

    # A failed rebuild must not strand an existing installation, including a
    # partially populated project .venv whose Python executable is missing.
    # Move it aside before attempting replacement; do not modify user files.
    original_exists = VENV.exists() or VENV.is_symlink()
    backup: Path | None = None
    incompatible = (
        original_exists and (
            not installed.is_file()
            # Probe with the setup environment: an MSYS2 interpreter cannot even
            # start without its PATH, which must not read as a healthy venv.
            or not works(installed, "import sys", env=env)
        )
    )
    with _DeferredInterrupt() as interrupt:
        try:
            if incompatible:
                backup = VENV.with_name(f".venv-incompatible-{time.time_ns()}")
                VENV.rename(backup)
                interrupt.checkpoint()
                say(f"Preserved stale environment at {backup}")
            if not venv_python().is_file():
                say(f"Creating isolated virtual environment: {VENV}")
                checked_run([str(python), "-m", "venv", *venv_site_flags(),
                             str(VENV)], env=env)
                interrupt.checkpoint()
            installed = venv_python()
            if (not works(installed, CAST_DEPENDENCIES_CHECK, env=env) or
                    not works(installed, PROJECT_DEPENDENCIES_CHECK, env=env)):
                # The project declares its dependencies in pyproject.toml. Install
                # missing runtime packages and the project in editable mode into
                # the *selected venv* so every launcher resolves the same runtime.
                if os.name == "nt":
                    copy_native_psutil(python, installed, env)
                checked_run([str(installed), "-m", "pip", "install",
                             "--disable-pip-version-check", *PIP_PACKAGES,
                             "-e", str(ROOT)], env=env)
                interrupt.checkpoint()
            if not works(installed, CAST_DEPENDENCIES_CHECK, env=env) or not works(
                    installed, PROJECT_DEPENDENCIES_CHECK, env=env):
                raise SetupError("SmoothCast runtime packages could not be installed "
                                 "(catt, PyChromecast, psutil, zeroconf, segno, dbus-fast, smoothcast).")
            missing = check_tools(env)
            if missing:
                raise SetupError("Media dependencies are missing: " + ", ".join(missing))
            interrupt.checkpoint()
            return installed
        except BaseException:
            # Never delete a pre-existing environment. Only the replacement tree
            # created after the backup (or a brand new install) is disposable.
            # A failed VENV.rename(backup) leaves the original in place: only a
            # backup that actually exists proves VENV is our replacement tree.
            if (backup is not None and backup.exists()) or not original_exists:
                try:
                    if VENV.is_symlink():
                        VENV.unlink()
                    elif VENV.is_dir():
                        shutil.rmtree(VENV)
                    elif VENV.exists():
                        VENV.unlink()
                    if backup is not None:
                        backup.rename(VENV)
                        say(f"Rebuild failed; restored previous environment: {VENV}")
                except OSError as restore_error:
                    raise SetupError(
                        "SmoothCast setup failed and automatic rollback also failed. "
                        f"Previous environment preserved at {backup}; "
                        f"restore it manually to {VENV}: {restore_error}"
                    ) from restore_error
            raise

def reconcile_managed_reference(root: Path | None = None) -> str:
    """Retire a stale managed-generation reference so the fresh install runs (#3106)."""
    import managed_activation
    root = ROOT if root is None else root
    try:
        outcome = managed_activation.reconcile_install(root)
    except (managed_activation.ActivationError, OSError) as exc:
        say(f"Managed generation reference not reconciled ({exc}); launch will prefer this install.")
        return "failed"
    if outcome == "retired":
        say("Retired the older managed generation; the next launch runs this install.")
    elif outcome == "busy":
        say("An update is switching generations; this install will still take precedence at launch.")
    return outcome


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bootstrap SmoothCast from Python 3.10+")
    parser.add_argument("--target", choices=("linux", "macos", "windows"), required=True)
    parser.add_argument("--check", action="store_true",
                        help="Verify only; never install or modify anything")
    parser.add_argument("--no-shortcuts", action="store_true")
    parser.add_argument("--link-tools", action="store_true",
                        help="Install or check optional yt-dlp and aria2c engines; does not enable guest downloads")
    parser.add_argument("--install-dir", help="Install application at this location")
    parser.add_argument("-y", "--yes", action="store_true",
                        help="Accept the default install directory without prompting")
    parser.add_argument("--in-place", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--clean-runtime", action="store_true", help="rebuild app runtime in the operator installer")
    args = parser.parse_args(argv)
    actual = {"Linux": "linux", "Darwin": "macos",
              "Windows": "windows"}.get(platform.system())
    if args.target != actual:
        parser.error(f"{args.target} setup cannot run on {platform.system()}")
    if sys.version_info < (3, 10):
        parser.error("Python 3.10+ is the initial prerequisite.")
    try:
        say(f"Operating system: {args.target}; bootstrap Python: {sys.version.split()[0]}")
        if args.in_place and args.install_dir:
            raise SetupError("--in-place and --install-dir are mutually exclusive")
        # Interactive native entrypoints use the same end-to-end operator
        # installer as sc.py --install. Internal, check and CI jobs stay setup-only.
        if (not args.in_place and not args.check and not args.no_shortcuts and not args.link_tools
                and (args.clean_runtime or (not args.yes and sys.stdin and sys.stdin.isatty()))
                and os.environ.get("SMOOTHCAST_TEST_CONTEXT") != "1"):
            command = [sys.executable, str(ROOT / "sc.py"), "--install"]
            if args.install_dir:
                command.extend(["--install-dir", args.install_dir])
            if args.yes:
                command.append("--yes")
            if args.clean_runtime:
                command.append("--clean-runtime")
            return subprocess.call(command)
        if args.clean_runtime:
            raise SetupError("--clean-runtime requires the operator installer (sc.py --install)")
        if not args.in_place:
            destination = install_location.select_directory(
                args.target, explicit=args.install_dir, yes=args.yes, check=args.check,
            )
            if destination.resolve() == ROOT.resolve():
                # The platform script may itself be run from an already installed
                # application. This is a safe repair, not a recursive copy.
                registered = install_location.previous_directory(args.target)
                known_install = (
                    not destination.is_symlink()
                    and registered is not None
                    and registered.resolve() == ROOT.resolve()
                    and (ROOT / "setup" / "bootstrap.py").is_file()
                    and 'name = "smoothcast"' in
                    (ROOT / "pyproject.toml").read_text(encoding="utf-8")
                )
                # A missing venv is exactly the condition that requires repair.
                # Only a known registered install (or an existing venv) may
                # take this implicit in-place path; never adopt a checkout.
                if not (ROOT / ".venv").exists() and not known_install:
                    raise SetupError("Use --in-place to install a source checkout in place")
                say("Repairing existing installation in place")
            else:
                install_location.validate_destination(ROOT, destination)
                child = [sys.executable, str(destination / "setup" / "bootstrap.py"),
                         "--target", args.target, "--in-place", "--yes"]
                if args.link_tools:
                    child.append("--link-tools")
                if args.check:
                    if not (destination / "setup" / "bootstrap.py").is_file():
                        raise SetupError(f"No SmoothCast installation at {destination}")
                    checked_run([*child, "--check", "--no-shortcuts"])
                else:
                    with install_location.installed_sources(ROOT, destination):
                        checked_run([*child, *(["--no-shortcuts"] if args.no_shortcuts else [])])
                        install_location.remember_directory(args.target, destination)
                say(f"SmoothCast location: {destination}")
                return 0
        with (nullcontext() if args.check else install_location.bootstrap_runtime_lock(ROOT)):
            if not args.check:
                # Direct and delegated in-place provisioning must both honour
                # durable playback protection before any runtime or package writes.
                # The bootstrap owns the provisioning lock throughout these writes.
                install_location._refuse_service_maintenance(ROOT)
                install_location._refuse_pinned_runtime(ROOT)
            install = {"linux": install_linux, "macos": install_macos,
                       "windows": install_windows}[args.target]
            python, env = install(check=args.check)
            if args.link_tools:
                install_link_tools(args.target, env, check=args.check)
            if args.target == "linux" and not args.check:
                try:
                    install_link_search_tools(env)
                except SetupError as exc:
                    # Local casting remains usable on restricted/unsupported hosts.
                    say(f"External search prerequisites unavailable: {exc}")
            isolated = ensure_venv(python, env, check=args.check)
            if not args.check:
                native_runtime.save(VENV, target=args.target, native_python=python, env=env)
            if not args.check and not args.no_shortcuts:
                checked_run([str(isolated), str(ROOT / "setup" / "shortcuts.py"),
                             "--target", args.target], env=env)
            say(f"Verified Python/catt/FFmpeg: {isolated}")
            if not args.check:
                initialize_install_state(isolated, env)
                reconcile_managed_reference()
                say(f"Installed. Launch with: {isolated} {ROOT / 'sc.py'}")
            if args.target == "linux" and not args.check and not args.no_shortcuts and not (ROOT / ".git").exists():
                try:       # best effort: self-update every ~10 min while the node runs (#626)
                    deferred_timer = os.environ.get("SMOOTHCAST_CLEAN_MAINTENANCE") == "1"
                    written = auto_update.install_timer(ROOT, enable=not deferred_timer)
                    if written == []:
                        say("Automatic updates: managed by the registered boot service; legacy timer not needed.")
                    elif deferred_timer:
                        say("Automatic update timer prepared; clean installer will start it after live build verification.")
                    else:
                        say("Automatic updates: checking develop about every 30 seconds after each completed check; switches only when playback and transfers are safe.")
                except OSError as exc:
                    say(f"Automatic update timer not installed ({exc}); update with bounce.py.")
            if os.environ.get("SMOOTHCAST_INSTALL_PHASE") == "prepare" and not args.check:
                say("Application files and runtime prepared; live WebUI readiness has not yet been checked.")
            else:
                install_summary.report(ROOT, checked=args.check)
            return 0
    except (SetupError, ValueError, OSError) as exc:
        print(f"[SmoothCast setup] FAILED: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
