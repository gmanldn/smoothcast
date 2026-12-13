"""Detect a dpkg-owned SmoothCast install so the source updater leaves it alone (#5165).

Only trees under the system prefixes are ever checked, with one bounded ``dpkg -S`` call and
no shell. ``None`` means unknown (dpkg missing, timed out or errored); the updater treats it as
not allowed. Nothing here elevates privilege, edits files or starts a service.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import subprocess

SYSTEM_PREFIXES = ("/usr", "/opt", "/lib", "/bin", "/sbin")
TIMEOUT_S = 5.0


def _under_system_prefix(path: Path) -> bool:
    text = path.as_posix()
    return any(text == p or text.startswith(p + "/") for p in SYSTEM_PREFIXES)


def package_managed(root: Path, *, run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> bool | None:
    """True when a package owns ``root``, False when clearly not, None when unknown."""
    root = Path(root)
    if not _under_system_prefix(root):
        return False
    try:
        done = run(["dpkg", "-S", "--", str(root)], capture_output=True, text=True, timeout=TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode == 0:
        return True
    return False if done.returncode == 1 else None


def source_update_allowed(root: Path, *, run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> bool:
    """The source updater may modify ``root`` only when it is clearly not package managed."""
    return package_managed(root, run=run) is False


def update_notice(version: str) -> str:
    """Truthful message for a newer qualified package; the user chooses whether to run it."""
    return (f"SmoothCast {version} is available as a package update. This install is managed by apt, "
            "so SmoothCast will not change it itself. To update, run: sudo apt update && sudo apt install smoothcast")
