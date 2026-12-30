"""Ubuntu's AppArmor limit on user namespaces, and what it rules out here (#9905).

Ubuntu stops ordinary programs from creating the isolated space the bundled link
launchers need. Nothing the host installs can help, so setup, Settings and Find
all name this limit instead. Never changes the setting. Standard library only.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

_USERNS_LIMIT = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
# Ubuntu's AppArmor setting is on, and these are what it refuses on this computer.
_UBUNTU_DOWNLOADS = ("Ubuntu's AppArmor setting blocks the isolated space magnet downloads need, "
                     "so they are not available on Ubuntu yet")
_UBUNTU_SEARCH_WORKS = "; magnet search is not affected"
_UBUNTU_ALL = ("Ubuntu's AppArmor setting blocks the isolated space magnet search and downloads need, "
               "so neither is available on this Ubuntu version yet")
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


def namespace_block() -> str:
    """What Ubuntu's AppArmor setting rules out here: "", "downloads" or "all" (#9905).

    Tests the system itself, so a computer whose owner allows the bundled
    launchers is not refused. It decides only what is offered: a launcher still
    has to pass the isolation test.
    """
    if os.environ.get("SMOOTHCAST_LINK_SANDBOX"):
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
