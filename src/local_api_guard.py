"""Peer-credential and singleton-lock helpers for the local API transport (#1232). GTK-free."""
from __future__ import annotations

import socket
import struct
from pathlib import Path

import ipc_platform
from ipc_platform import AlreadyRunning  # noqa: F401 - re-exported


def peer_uid(conn: socket.socket) -> int | None:
    """uid of the connected peer, or None when the platform cannot say (Windows: token auth instead)."""
    if ipc_platform.is_windows():
        return None
    try:
        if hasattr(socket, "SO_PEERCRED"):
            raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3I"))
            return int(struct.unpack("3I", raw)[1])
        local_peercred = 0x001  # macOS/BSD LOCAL_PEERCRED (struct xucred: u_int version, uid_t uid, ...); uids are unsigned
        raw = conn.getsockopt(0, local_peercred, 76)
        return int(struct.unpack("=II", raw[:8])[1])
    except (OSError, struct.error):
        return None


def _acquire_lock(path: Path) -> int | None:
    """Exclusive non-blocking lock fd on ``path``; raise AlreadyRunning if held (see ipc_platform)."""
    return ipc_platform.acquire_lock(path)
