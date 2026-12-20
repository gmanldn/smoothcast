"""Linux kernel-backed profile-owner admission for the experimental real agent.

A PID receipt or a busy lock alone does not identify the holder. Compare the
kernel flock record against both canonical lock inodes and the authenticated
peer PID. This is cooperating same-user fencing, not a security boundary
against an adversarial process sharing the same operating-system account.
No lock acquisition, signal, or owner-marker write occurs here.
"""
from __future__ import annotations

import math
import os
from pathlib import Path
import stat
import sys

import ipc_platform
import owner_arbitration
import process_identity

MAX_LOCK_BYTES = 1024 * 1024


MAX_FDS = 1 << 16  # kernel fd ceiling; a busy core holds thousands of sockets


def _lock_identity(path: Path) -> tuple[int, int]:
    """Trusted ``(st_dev, st_ino)`` of a lock file, in stat()'s own device space."""
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != ipc_platform.current_user() or info.st_mode & 0o077):
        raise PermissionError("profile lock identity untrusted")
    return info.st_dev, info.st_ino


def _owned_inodes(raw: bytes, pid: int) -> set[int]:
    """Inodes of whole-file exclusive flock records for this exact PID.

    The device field is deliberately ignored: /proc prints the superblock
    device, stat() may report a per-subvolume one (btrfs), and the two never
    compare. Callers pin the device by stat()ing the very fd the record is
    read from (see ``_holds_exclusive_locks``).
    """
    inodes = set()
    for line in raw.splitlines():
        parts = line.split()
        if (len(parts) != 8 or parts[1:4] != [b"FLOCK", b"ADVISORY", b"WRITE"]
                or parts[4] != str(pid).encode("ascii") or parts[6:] != [b"0", b"EOF"]):
            continue
        inodes.add(int(parts[5].split(b":")[2], 10))
    return inodes


def _holds_exclusive_locks(pid: int, identities: set[tuple[int, int]]) -> bool:
    """True when ``pid`` holds a whole-file exclusive flock on every identity.

    Walk the PID's open fds once; an fd names a lock file when its stat() equals
    the path's lstat() (same device namespace, so exact on every filesystem).
    That fd's own fdinfo ``lock:`` lines are the kernel's record of locks held
    through that open file, so no cross-namespace device compare is needed.
    """
    pending = set(identities)
    try:
        entries = os.scandir(f"/proc/{pid}/fd")
    except OSError:
        return False
    with entries:
        for count, entry in enumerate(entries):
            if not pending:
                break
            if count >= MAX_FDS:
                return False
            try:
                info = os.stat(entry.path)
                identity = (info.st_dev, info.st_ino)
                if identity not in pending:
                    continue
                with Path(f"/proc/{pid}/fdinfo/{entry.name}").open("rb") as stream:
                    raw = stream.read(MAX_LOCK_BYTES + 1)
            except OSError:
                continue  # fd closed between listing and reading
            if len(raw) > MAX_LOCK_BYTES:
                return False
            lines = b"\n".join(
                line.split(b":", 1)[1].strip() for line in raw.splitlines()
                if line.startswith(b"lock:"))
            if identity[1] in _owned_inodes(lines, pid):
                pending.discard(identity)
    return not pending


def is_profile_core_owner(pid: int, started: float) -> bool:
    """Fail closed when kernel evidence is absent, stale, or unavailable."""
    if not sys.platform.startswith("linux") or type(pid) is not int or pid <= 1:
        return False
    try:
        birth = process_identity.start_time(pid)
        if (not math.isfinite(started) or started <= 0 or birth <= 0
                or abs(birth - started) > 0.01):
            return False
        profile = owner_arbitration.owner_lock_path()
        core = owner_arbitration.core_lock_path()
        identities = {_lock_identity(profile), _lock_identity(core)}
        if len(identities) != 2:
            return False
        if not _holds_exclusive_locks(pid, identities):
            return False
        birth = process_identity.start_time(pid)
        return (identities == {_lock_identity(profile), _lock_identity(core)}
                and birth > 0 and abs(birth - started) <= 0.01)
    except (OSError, ValueError, TypeError, OverflowError):
        return False
