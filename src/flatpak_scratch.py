"""The Flatpak's temporary files: one folder for each run, and what earlier runs left is cleared (#10766).

In the Flatpak they are on disk in ``/var/tmp``, which only this app sees, and a restart of the computer
does not empty it. A folder is kept while the run that made it, or a program it started, is still there.
"""
from __future__ import annotations

import fcntl
import os
from pathlib import Path
import re
import shutil
import tempfile
import time

ROOT = Path("/var/tmp")
PREFIX = "smoothcast-run-"
LOCK = ".running"
_held: list[int] = []   # open, and so locked, until this process ends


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


def _abandoned(folder: Path) -> bool:
    try:
        lock = os.open(folder / LOCK, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        # It was stopped before it made the lock, unless another copy is making it right now.
        return time.time() - folder.stat().st_mtime > 60 and not _in_use(folder)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False                 # another copy of the app
    finally:
        os.close(lock)
    return not _in_use(folder)


def clear(root: Path = ROOT) -> int:
    """Remove what earlier runs left. Returns how many folders are gone."""
    gone = 0
    for folder in root.iterdir():
        try:
            if (re.fullmatch(PREFIX + r"[a-z0-9_]{8}", folder.name) and not folder.is_symlink() and folder.is_dir()
                    and folder.stat().st_uid == os.getuid() and _abandoned(folder)):
                shutil.rmtree(folder)
                gone += 1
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
        lock = os.open(folder / LOCK, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return root
    _held.append(lock)
    os.environ["TMPDIR"] = tempfile.tempdir = str(folder)
    return folder
