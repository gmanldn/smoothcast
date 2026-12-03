"""Peer-credential and singleton-lock helpers for the local API transport (#1232). GTK-free."""
from __future__ import annotations

import os
import socket
import struct
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: named-pipe transport is tracked separately (#1232)
    fcntl = None  # type: ignore[assignment]


def peer_uid(conn: socket.socket) -> int | None:
    """uid of the connected peer, or None when the platform cannot say."""
    try:
        if hasattr(socket, "SO_PEERCRED"):
            raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            return int(struct.unpack("3i", raw)[1])
        local_peercred = 0x001  # macOS/BSD LOCAL_PEERCRED (struct xucred: version, uid, ...)
        raw = conn.getsockopt(0, local_peercred, 76)
        return int(struct.unpack("=Ii", raw[:8])[1])
    except (OSError, struct.error):
        return None


class AlreadyRunning(RuntimeError):
    """Another live core holds this user's socket lock."""


def _acquire_lock(path: Path) -> int | None:
    """Exclusive non-blocking lock fd on ``path``; raise AlreadyRunning if held."""
    if fcntl is None:
        return None
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise AlreadyRunning("smoothcast core is already running for this user") from None
    except OSError:
        os.close(fd)
        raise
    return fd
