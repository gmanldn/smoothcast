"""Nonblocking OS fence for a cooperating independent service lifecycle owner.

The directory is an existing, trusted, private per-installation owner directory.
A persistent lock inode is never removed; process exit releases its ownership.
This does not grant process signalling authority or prove service isolation.
"""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import re
import stat


def _private(info, *, directory=False):
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    return (kind(info.st_mode) and info.st_uid == os.getuid()
            and not info.st_mode & 0o077 and (directory or info.st_nlink == 1))


@contextmanager
def reserve(directory: Path, service: str):
    """Yield True under a private POSIX lock, False on known contention.

    Unsupported platforms and uncertain identity raise; never fall back to an
    in-memory lock. All lifecycle entry points must cooperate with this fence.
    """
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
        raise OSError("native service lifecycle fence unavailable")
    import fcntl

    if not isinstance(service, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", service):
        raise ValueError("invalid service name")
    directory = Path(directory).absolute()
    parent = directory.lstat()
    if directory.resolve() != directory or not _private(parent, directory=True):
        raise PermissionError("service lifecycle directory must be canonical and private")
    # Anchor lock creation to the verified directory, not a pathname that
    # could have been replaced between validation and open.
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        opened_parent = os.fstat(directory_fd)
        if not _private(opened_parent, directory=True) or not os.path.samestat(parent, opened_parent):
            raise OSError("service lifecycle directory identity changed")
        name = "." + service + ".rollout.lock"
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(name, flags, 0o600, dir_fd=directory_fd)
        try:
            info = os.fstat(fd)
            if not _private(info):
                raise PermissionError("unsafe service lifecycle lock")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            # The owner must never unlink lock paths or replace their directory.
            current = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            current_parent = directory.lstat()
            if (not _private(current) or not _private(current_parent, directory=True)
                    or not os.path.samestat(info, current) or not os.path.samestat(parent, current_parent)
                    or directory.resolve() != directory):
                raise OSError("service lifecycle lock identity changed")
            yield True
        finally:
            os.close(fd)
    finally:
        os.close(directory_fd)
