"""The Flatpak's temporary files: one folder for each run, and what earlier runs left is cleared (#10766).

In the Flatpak they are on disk in ``/var/tmp``, which only this app sees, and a restart of the computer
does not empty it. A folder is kept while the run that made it, or a program it started, is still there.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import tempfile
import time

import ipc_platform

ROOT = Path("/var/tmp")
PREFIX = "smoothcast-run-"
LOCK = ".running"
_held: list[int | None] = []   # open, and so locked, until this process ends


def _in_use(folder: Path) -> bool:
    """Whether a program of this sandbox still works there: a child can outlive the run that started it."""
    name = os.fsencode(folder.name)
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit() and int(entry.name) != os.getpid():
            for part in ("environ", "cmdline"):
                try:
                    if name in (entry / part).read_bytes():
                        return True
                except FileNotFoundError:
                    break      # it has just ended
                except PermissionError:
                    continue   # not one of ours
                except OSError:
                    break
    return False


def _clear_one(folder: Path) -> bool:
    """Remove the folder unless it is in use. Its lock is held meanwhile, so no starting copy can take it."""
    made = (folder / LOCK).is_file()
    if not made and time.time() - folder.stat().st_mtime < 60:
        return False   # another copy may be making its lock right now; an old one was stopped before that
    try:
        lock = ipc_platform.acquire_lock(folder / LOCK)
    except ipc_platform.AlreadyRunning:
        return False   # another copy of the app
    try:
        if _in_use(folder):
            return False
        shutil.rmtree(folder)
        return True
    finally:
        ipc_platform.release_lock(lock)


def clear(root: Path = ROOT) -> int:
    """Remove what earlier runs left. Returns how many folders are gone."""
    gone = 0
    for folder in root.iterdir():
        try:
            if (re.fullmatch(PREFIX + r"[a-z0-9_]{8}", folder.name) and not folder.is_symlink() and folder.is_dir()
                    and folder.stat().st_uid == ipc_platform.current_user()):
                gone += _clear_one(folder)
        except OSError:
            continue   # the next start tries again
    return gone


def begin(root: Path = ROOT) -> Path:
    """Give this run, and every program it starts, a temporary folder of its own.

    Without one, as on a full disk, the app still starts and uses the folder around them.
    """
    try:
        clear(root)
        folder = Path(tempfile.mkdtemp(prefix=PREFIX, dir=root))
        _held.append(ipc_platform.acquire_lock(folder / LOCK))
    except (OSError, ipc_platform.AlreadyRunning):
        return root
    os.environ["TMPDIR"] = tempfile.tempdir = str(folder)
    return folder
