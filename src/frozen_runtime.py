"""Commands and private child dispatch for a PyInstaller-frozen SmoothCast.

In a bundle sys.executable is SmoothCast, NOT a Python interpreter. Never
pass source .py paths to it or fall back to an ambient catt installation.
Helper flags are only intercepted when the current process is frozen.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import sys

SERVER_FLAG = "--_smoothcast-hls-server"
CATT_FLAG = "--_smoothcast-catt"
CAST_HELPER_FLAG = "--_smoothcast-cast-helper"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


HOMEBREW_FOLDERS = ("/opt/homebrew/bin", "/usr/local/bin")  # Apple silicon, Intel


def add_homebrew_to_path() -> None:
    """Let the packaged macOS app find Homebrew's FFmpeg (#10484).

    Finder starts apps with only the system folders on PATH. The two fixed folders go last,
    so nothing already found changes, and child processes inherit them. The user can write
    to them, so never when running as root.
    """
    if not is_frozen() or sys.platform != "darwin" or os.geteuid() == 0:
        return
    path = os.environ.get("PATH") or os.defpath
    known = path.split(":")
    os.environ["PATH"] = ":".join([path, *(folder for folder in HOMEBREW_FOLDERS if folder not in known)])


def restore_library_path() -> None:
    """Keep the Linux package's own libraries away from the computer's tools (#10484).

    PyInstaller puts them first on LD_LIBRARY_PATH, which every child inherits: a browser
    helper, FFmpeg or curl built for a newer OpenSSL then cannot start. This process has
    already read the variable. Our own programs need it, so the reset flag makes their
    loader set it again.
    """
    if not is_frozen() or not sys.platform.startswith("linux"):
        return
    os.environ.pop("LD_LIBRARY_PATH", None)
    original = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
    if original:
        os.environ["LD_LIBRARY_PATH"] = original
    os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"


BUILD_COMMIT_FILE = "build_commit.txt"


def build_commit() -> str | None:
    """Source commit that ``build_release.py`` baked inside this bundle, else None.

    Read only from the bundle's own data directory: a ``.git`` or marker planted
    beside an installed payload must never name the running code (#533).
    """
    root = getattr(sys, "_MEIPASS", None)
    if not is_frozen() or not root:
        return None
    try:
        revision = (Path(root) / BUILD_COMMIT_FILE).read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None
    return revision if re.fullmatch(r"[0-9a-f]{40}", revision) else None


def server_command(source_script: Path) -> list[str]:
    if is_frozen():
        return [sys.executable, SERVER_FLAG]
    return [sys.executable, str(source_script)]


def install_root() -> Path:
    """Folder holding the frozen executables and the bundled ffmpeg sidecars (#530)."""
    return Path(sys.executable).parent


def bundled_program(name: str) -> str | None:
    """A program of the package's own beside the app: yt-dlp (#10696), and qjs where the system's is too old."""
    program = install_root() / (name + ".exe" if sys.platform == "win32" else name)
    return str(program) if program.is_file() and os.access(program, os.X_OK) else None


FLATPAK_ROOT = Path("/app/share/smoothcast")


def in_flatpak() -> bool:
    """Whether this is our Flatpak, whose files and launcher nobody but Flatpak can change (#10766)."""
    return sys.platform.startswith("linux") and Path("/.flatpak-info").is_file() and FLATPAK_ROOT.is_dir()


def packaged_launcher() -> str:
    """The launcher that the Windows (#10727) or macOS package (#10800) or the Flatpak (#10766) brings; else empty."""
    if in_flatpak():
        program = FLATPAK_ROOT / "scripts" / "link-sandbox"
        return str(program) if program.is_file() else ""
    if sys.platform not in ("win32", "darwin") or not is_frozen():
        return ""
    program = install_root() / ("link-sandbox.exe" if sys.platform == "win32" else "link-sandbox")
    return str(program) if program.is_file() else ""


def magnets_unsupported() -> str:
    """Name of a system whose bundled launcher, if any, cannot do BitTorrent, or empty on Linux."""
    return unsupported_platform() or ("" if not packaged_launcher() else "Flatpak" if in_flatpak() else _system_name())


def unsupported_platform() -> str:
    """Name of a system with no bundled launcher at all, or empty on Linux."""
    return "" if sys.platform.startswith("linux") or packaged_launcher() else _system_name()


def _system_name() -> str:
    if sys.platform.startswith(("win", "cygwin")):
        return "Windows"
    return "macOS" if sys.platform == "darwin" else "this system"


def prepare_launcher(program: str) -> tuple[bool, str]:
    """The program's own one-time setup: (True, its path), or (False, why not)."""
    import subprocess
    try:
        done = subprocess.run([program, "--prepare"], stdin=subprocess.DEVNULL, capture_output=True, timeout=150, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"could not prepare the launcher: {type(exc).__name__}"
    if done.returncode:
        return False, "could not prepare the launcher: " + done.stderr.decode("utf-8", "replace").strip()[-300:]
    return True, program


def keep_inherited_access(path: Path) -> bool:
    """Give one file that the Windows worker made the permissions of its folder, and no others.

    Call it when the worker has ended and the file is known to be an ordinary one with a single name.
    """
    if sys.platform != "win32" or not packaged_launcher():
        return True
    import subprocess
    program = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "icacls.exe"
    try:
        return subprocess.run([str(program), str(path), "/reset", "/L", "/Q"], stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=60, check=False, creationflags=0x08000000).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def companion_executable() -> Path:
    """Return the shipped console-enabled executable; required for CATT JSON.

    Windows GUI-subsystem executables may not expose stdout or stderr to
    capture_output=True. Failing closed is safer than an empty scan response.
    """
    executable = install_root() / Path(sys.executable).name
    if executable.stem == "SmoothCastCLI":
        return executable
    companion = executable.with_name("SmoothCastCLI" + executable.suffix)
    if not companion.is_file():
        raise FileNotFoundError(
            f"Missing SmoothCast console helper: {companion}. Reinstall the full bundle."
        )
    return companion


def is_our_catt_helper(executable: str) -> bool:
    if not is_frozen():
        return False
    try:
        return Path(executable).resolve() == companion_executable().resolve()
    except (OSError, ValueError):
        return False


def catt_command(external_binary: str, args: list[str]) -> list[str]:
    if is_frozen():
        return [str(companion_executable()), CATT_FLAG, *args]
    return [external_binary, *args]


def cast_helper_command(source_script: Path, args: list[str]) -> list[str]:
    """Command for ``headless_cast_helper``, which offers a film to a Cast receiver (#10484)."""
    if is_frozen():
        return [str(companion_executable()), CAST_HELPER_FLAG, *args]
    return [sys.executable, str(source_script), *args]


def dispatch_frozen_helper(args: list[str]) -> int | None:
    """Handle only our frozen subprocess roles; ordinary CLI remains unchanged."""
    if not is_frozen() or not args:
        return None
    if args[0] == SERVER_FLAG:
        options = args[1::2]
        if (len(args) % 2 == 0 or len(set(options)) != len(options)
                or any(option not in ("--port", "--bind") for option in options)):
            return 2
        from server import main as serve
        serve(args[1:])
        return 0
    if args[0] == CATT_FLAG:
        from catt.cli import main as catt_main

        original = sys.argv
        try:
            # CATT's Click entry point reads sys.argv itself.
            sys.argv = ["catt", *args[1:]]
            result = catt_main()
        finally:
            sys.argv = original
        return result if isinstance(result, int) else 0
    return None
