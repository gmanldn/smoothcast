"""Narrow offline recovery of a missing or syntactically broken installed updater.

Only a manifest-verified copy of the same installed revision may repair the
flat updater. A newer staged build is an update, not a repair; it must use the
normal qualified activation transaction. Never rewrite version/build markers.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat
import tempfile

import checkout_refresh
import install_location
import managed_activation

MAX_FILE_BYTES = 2 * 1024 * 1024
UPDATER = Path("setup/auto_update.py")


def _read(path: Path) -> bytes:
    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FILE_BYTES:
            raise OSError("unsafe updater file")
        data = stream.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise OSError("oversized updater file")
    return data


def _healthy(path: Path) -> bool:
    try:
        compile(_read(path), str(path), "exec")
        return True
    except (OSError, SyntaxError, ValueError):
        return False


def repair(installed: Path) -> str | None:
    """No network, no execution of staged code; leave a healthy updater alone."""
    installed = Path(installed)
    target = installed / UPDATER
    if _healthy(target):
        return None
    if not hasattr(os, "O_NOFOLLOW"):
        return "installed updater needs repair; rerun the installer"
    if (installed.is_symlink() or (installed / ".git").exists()
            or target.parent.is_symlink() or not target.parent.is_dir()
            or target.is_symlink() or (installed / "src").is_symlink()):
        return "installed updater repair refused unsafe installation path"
    try:
        with install_location.update_lock(installed), install_location._transaction_lock(installed):
            if _healthy(target):
                return None
            revision = checkout_refresh.installed_revision(installed)
            if not revision:
                return "installed updater needs repair; installed revision unknown, rerun installer"
            release = installed / "releases" / revision
            if not release.is_dir():
                return "installed updater needs repair; no same-revision recovery copy, rerun installer"
            managed_activation.verify_release(installed, revision)
            data = _read(release / UPDATER)
            compile(data, str(target), "exec")
            # Single-file replacement is atomic, so a failed write cannot
            # leave the previously installed file half-copied.
            temp = None
            try:
                with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".updater-repair-",
                                                 delete=False) as stream:
                    temp = Path(stream.name)
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.chmod(temp, 0o644)
                os.replace(temp, target)
            finally:
                if temp is not None:
                    temp.unlink(missing_ok=True)
            return f"installed updater repaired from verified build {revision[:12]}"
    except install_location.InstallBusy:
        return None
    except (OSError, ValueError, SyntaxError, managed_activation.ActivationError) as exc:
        return f"installed updater repair refused ({type(exc).__name__}); rerun installer"
