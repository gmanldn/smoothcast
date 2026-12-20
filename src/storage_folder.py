"""Validate a user-chosen buffering/upload storage folder before use (#767). Pure: no GUI, no network.

``choose`` returns the folder to use and a plain reason. A rejected choice never
raises and never changes the current folder, so Preferences can keep the old one.
"""
from __future__ import annotations

import os
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path

MARKER = "smoothcast-storage"          # SmoothCast only ever manages this subfolder
MIN_FREE_BYTES = 5 * 1024 ** 3         # warn below 5 GiB


@dataclass(frozen=True)
class Choice:
    ok: bool
    folder: Path | None     # the SmoothCast subfolder to use (None when rejected)
    reason: str             # "" when fine; otherwise a friendly sentence
    warning: str = ""       # accepted, but the user should know (low free space)


def _reject(reason: str) -> Choice:
    return Choice(False, None, reason)


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def choose(requested: str | os.PathLike, *, app_root: Path, disk_usage=shutil.disk_usage,
           min_free: int = MIN_FREE_BYTES) -> Choice:
    """Check *requested*; on success return ``<requested>/smoothcast-storage`` (created 0700)."""
    try:
        base = Path(requested).expanduser()
        if not base.is_absolute():
            return _reject("Choose a full folder path.")
        if base.is_symlink():
            return _reject("That folder is a link; choose the real folder.")
        base.mkdir(parents=True, exist_ok=True)
        real = base.resolve(strict=True)
        if _inside(real, Path(app_root).resolve()):
            return _reject("That folder is inside the SmoothCast install; choose one outside it.")
        info = real.stat()
        getuid = getattr(os, "getuid", None)
        if getuid is not None and info.st_uid != getuid():
            return _reject("That folder belongs to another user.")
        # Windows reports the world-writable bit on every directory (access is by ACL).
        if os.name != "nt" and info.st_mode & stat.S_IWOTH:
            return _reject("That folder is writable by everyone; choose a private one.")
        target = real / MARKER
        if target.is_symlink():
            return _reject("The SmoothCast subfolder is a link; remove it and try again.")
        target.mkdir(mode=0o700, exist_ok=True)
        if hasattr(os, "chmod") and os.name != "nt":
            os.chmod(target, 0o700)
        if not os.access(target, os.W_OK | os.X_OK):
            return _reject("SmoothCast cannot write to that folder.")
        warning = ""
        if disk_usage(target).free < min_free:
            warning = "That drive has little free space left; large casts may fail."
        return Choice(True, target, "", warning)
    except OSError as exc:
        return _reject(f"That folder cannot be used ({exc.strerror or type(exc).__name__}).")
    except (ValueError, TypeError):  # NUL byte or lone surrogate in a request-derived path
        return _reject("Choose a full folder path.")


CONFIG_KEY = "storage_folder"


def configured(app_root: Path, *, config_file: Path | None = None) -> Path | None:
    """The validated user-chosen folder from config.json, or None to use the default.

    A missing, unreadable or now-invalid choice falls back to the default; it is never
    followed blindly. Callers use ``<result>/portal-uploads`` etc. for their own data.
    """
    import config_read
    try:
        if config_file is None:
            import paths
            config_file = paths.config_dir() / "config.json"
    except (OSError, ValueError):
        return None
    cfg = config_read.read_config(config_file)
    raw = cfg.get(CONFIG_KEY) if isinstance(cfg, dict) else None
    if not isinstance(raw, str) or not raw.strip():
        return None
    choice = choose(raw, app_root=app_root)
    return choice.folder if choice.ok else None
