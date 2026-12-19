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


def _lock_key(path: Path) -> tuple[int, int, int]:
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != ipc_platform.current_user() or info.st_mode & 0o077):
        raise PermissionError("profile lock identity untrusted")
    major, minor = _superblock_dev(path, info.st_dev)
    return major, minor, info.st_ino


def _unescape_mount(field: str) -> str:
    return field.replace("\\040", " ").replace("\\011", "\t").replace("\\134", "\\")


def _superblock_dev(path: Path, st_dev: int) -> tuple[int, int]:
    """Device number the kernel prints in /proc/locks for files on ``path``.

    /proc/locks reports the superblock device. On btrfs ``stat`` reports a
    per-subvolume anonymous device instead, so a st_dev compare never matches.
    /proc/self/mountinfo carries the superblock device: use st_dev when it is a
    known mount device, otherwise the device of the longest covering mount.
    """
    plain = os.major(st_dev), os.minor(st_dev)
    target = os.path.realpath(path)
    best_len, best = -1, None
    seen = set()
    with Path("/proc/self/mountinfo").open("r", encoding="utf-8", errors="replace") as stream:
        for line in stream.read(MAX_LOCK_BYTES).splitlines():
            fields = line.split()
            if len(fields) < 5:
                continue
            maj, _, mnr = fields[2].partition(":")
            dev = (int(maj), int(mnr))
            seen.add(dev)
            mount = _unescape_mount(fields[4])
            if (target == mount or target.startswith(mount.rstrip("/") + "/")) \
                    and len(mount) > best_len:
                best_len, best = len(mount), dev
    if plain in seen or best is None:
        return plain
    return best


def _owned_keys(raw: bytes, pid: int) -> set[tuple[int, int, int]]:
    """Only whole-file exclusive flock records for this exact PID count."""
    keys = set()
    for line in raw.splitlines():
        parts = line.split()
        if (len(parts) != 8 or parts[1:4] != [b"FLOCK", b"ADVISORY", b"WRITE"]
                or parts[4] != str(pid).encode("ascii") or parts[6:] != [b"0", b"EOF"]):
            continue
        major, minor, inode = parts[5].split(b":")
        keys.add((int(major, 16), int(minor, 16), int(inode, 10)))
    return keys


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
        keys = {_lock_key(profile), _lock_key(core)}
        if len(keys) != 2:
            return False
        with Path("/proc/locks").open("rb") as stream:
            raw = stream.read(MAX_LOCK_BYTES + 1)
        if len(raw) > MAX_LOCK_BYTES or not keys <= _owned_keys(raw, pid):
            return False
        birth = process_identity.start_time(pid)
        return (keys == {_lock_key(profile), _lock_key(core)} and birth > 0
                and abs(birth - started) <= 0.01)
    except (OSError, ValueError, TypeError, OverflowError):
        return False
