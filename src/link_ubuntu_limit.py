"""Ubuntu's AppArmor limit on user namespaces, and what it rules out here (#9905).

Ubuntu stops ordinary programs from creating the isolated space the bundled link
launchers need. Ubuntu's packages carry a small helper for it (#10498). Without that
helper nothing the host installs can help, so setup, Settings and Find all name
this limit instead. Never changes the setting. Standard library only.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

import frozen_runtime

_USERNS_LIMIT = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
# Ubuntu's AppArmor setting is on, and these are what it refuses on this computer.
_UBUNTU_DOWNLOADS = ("Ubuntu's AppArmor setting blocks the isolated space magnet downloads need. "
                     "On Ubuntu they work only in SmoothCast's .deb package with its own helper")
_UBUNTU_SEARCH_WORKS = "; magnet search is not affected"
_UBUNTU_ALL = ("Ubuntu's AppArmor setting blocks the isolated space magnet search and downloads need. "
               "On Ubuntu they work only in SmoothCast's .deb package with its own helper")
# Only Ubuntu's packages have it, and it starts only the launchers in this folder.
HELPER = Path("/usr/lib/smoothcast/link-namespace")
_refused: dict[tuple[str, ...], bool] = {}


def namespaces_limited() -> bool:
    """Whether Ubuntu's own restriction on unprivileged user namespaces is on."""
    try:
        return _USERNS_LIMIT.read_text(encoding="ascii").strip() == "1"
    except (OSError, UnicodeError):
        return False


def _namespace_refused(command: tuple[str, ...]) -> bool:
    """Whether the system denies this harmless namespace test; asked once per process."""
    if command not in _refused:
        try:
            done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.PIPE, timeout=5, check=False,
                                  env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
            _refused[command] = done.returncode != 0 and (
                b"Operation not permitted" in done.stderr or b"Permission denied" in done.stderr)
        except (OSError, subprocess.SubprocessError):
            _refused[command] = False  # another fault; the isolation test reports it
    return _refused[command]


def _helper_ready() -> bool:
    """The installed package's own helper, as shipped, and able to run with its own rights."""
    if not getattr(sys, "frozen", False) or getattr(sys, "_MEIPASS", None) != str(HELPER.parent / "_internal"):
        return False
    try:
        info = HELPER.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o4755:
            return False
        # The kernel ignores the helper's rights for a service that gave up new ones.
        return "\nNoNewPrivs:\t0\n" in Path("/proc/self/status").read_text(encoding="ascii", errors="replace")
    except OSError:
        return False


def helper(*, peer: bool) -> Path | None:
    """The package's helper, only where Ubuntu refuses this launcher without it."""
    if not _helper_ready():
        return None
    block = _system_block()
    return HELPER if block == "all" or (peer and block) else None


def uses_helper(launcher: str) -> bool:
    """Whether this launcher file starts the package's helper."""
    try:
        last = Path(launcher).read_text(encoding="utf-8").splitlines()[-1]
    except (OSError, UnicodeError, IndexError):
        return False
    return last.startswith(f"exec {HELPER} ")


def namespace_block() -> str:
    """What Ubuntu's AppArmor setting rules out here: "", "downloads" or "all" (#9905)."""
    block = _system_block()
    return "" if block and _helper_ready() else block


def _system_block() -> str:
    """The same, without the package's helper.

    Tests the system itself, so a computer whose owner allows the bundled
    launchers is not refused. It decides only what is offered: a launcher still
    has to pass the isolation test.
    """
    if os.environ.get("SMOOTHCAST_LINK_SANDBOX") or frozen_runtime.in_flatpak():  # Flatpak makes its sandboxes itself
        return ""
    if not namespaces_limited():
        return ""
    bwrap, unshare = shutil.which("bwrap"), shutil.which("unshare")
    if bwrap and _namespace_refused((bwrap, "--ro-bind", "/", "/", "--unshare-net", "--", "/bin/true")):
        return "all"
    if unshare and _namespace_refused((unshare, "--user", "--map-root-user", "--net", "--", "/bin/true")):
        return "downloads"
    return ""


def namespace_block_text(block: str) -> str:
    if block == "downloads":
        return _UBUNTU_DOWNLOADS + (_UBUNTU_SEARCH_WORKS if shutil.which("bwrap") else "")
    return _UBUNTU_ALL if block else ""
