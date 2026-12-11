"""Delete a mesh-cached upload copy when its upload is deleted (#5547).

A copy the queue or playback still uses is never pulled: its key is remembered
(bounded) and ``sweep`` deletes it once the use has ended, called whenever the
queue is durably saved. No timers or polling.
"""
from __future__ import annotations

import os
from pathlib import Path
import threading

import fingerprint
import room_checkpoint


def cache_dir_for(server) -> Path | None:
    library = getattr(server, "library_browser", None)
    directory = getattr(library, "cache_dir", None)
    return Path(directory) if directory is not None else None


def _in_use(server) -> set[str] | None:
    """Files the queue or playback still reference; None when that is unknown."""
    uploads = getattr(server, "uploads", None)
    held: set[str] = set()
    checkpoint = getattr(uploads, "_checkpoint", None)
    if checkpoint is not None:
        result = room_checkpoint.load_checkpoint(checkpoint)
        if result.error is not None:
            return None
        held.update(os.path.realpath(item) for item in result.items)
    provider = getattr(uploads, "_active_playback_path", None)
    if provider is not None:
        try:
            playing = provider()
        except Exception:  # noqa: BLE001 - unknown playback state must block deletion
            return None
        if isinstance(playing, (str, os.PathLike)):
            held.add(os.path.realpath(playing))
        elif playing is not None:
            return None
    return held


PENDING_LIMIT = 64
_pending_lock = threading.Lock()


def _pending(server) -> set[str] | None:
    return server.__dict__.setdefault("mesh_cache_pending", set()) if hasattr(server, "__dict__") else None


def remember(server, key: str) -> None:
    with _pending_lock:
        pending = _pending(server)
        if pending is not None and (key in pending or len(pending) < PENDING_LIMIT):
            pending.add(key)  # over the limit the copy is left to normal cache eviction


def unremember(server, key: str | None) -> None:
    """A fresh copy of ``key`` was cached: it is wanted again, so cancel its pending delete."""
    with _pending_lock:
        pending = _pending(server)
        if pending is not None and key:
            pending.discard(key)


def _remove(server, key: str | None) -> tuple[int, bool]:
    """(copies removed, whether a copy is still in use or its use is unknown)."""
    directory = cache_dir_for(server)
    if directory is None or fingerprint.valid_key(key) is None:
        return 0, False
    held = _in_use(server)
    removed, busy = 0, held is None
    if held is not None:
        try:
            for path in directory.glob(key[3:] + ".*"):  # type: ignore[index]
                if path.name.endswith(".part"):
                    continue
                if os.path.realpath(path) in held:
                    busy = True
                    continue
                path.unlink(missing_ok=True)
                removed += 1
        except OSError:
            pass
    return removed, busy


def forget(server, key: str | None) -> int:
    """Remove this computer's cached copies of ``key``; returns how many went.

    A copy the queue or playback still uses (or whose use cannot be read) is
    never pulled; its key is remembered and ``sweep`` deletes it once the use
    ends.
    """
    removed, busy = _remove(server, key)
    if busy:
        remember(server, key)  # type: ignore[arg-type]
    return removed


def sweep(server) -> int:
    """Delete remembered copies whose use has ended; call when the queue changes."""
    with _pending_lock:
        pending = _pending(server)
        keys = list(pending) if pending else []
    removed = 0
    for key in keys:
        count, busy = _remove(server, key)
        removed += count
        if not busy:
            unremember(server, key)
    return removed
