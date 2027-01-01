"""Delete mesh-cached uploads (#5547); defer in-use or inaccessible copies.

Bounded pending keys are retried on durable queue saves, without polling.
"""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import threading
from typing import Iterator

import fingerprint
import queue_holds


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
        queued = queue_holds.held_items(Path(checkpoint))
        if queued is None:
            return None
        held.update(os.path.realpath(item) for item in queued)
    live_queue = getattr(uploads, "live_queue", None)
    if live_queue is not None:  # saving Up Next can fail, and then only the live one names the file
        try:
            held.update(os.path.realpath(item) for item in live_queue())
        except Exception:  # noqa: BLE001 - an unknown queue must block deletion
            return None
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


def held_now(host) -> set[str] | None:
    """Everything queued, playing or held in ``host``'s room right now, for cache eviction (#10334).

    None when any part of that is unknown: then nothing may be evicted.
    """
    try:
        server = host._portal.server
        uploads = server.uploads
        if uploads._checkpoint is None or uploads.live_queue is None or uploads._active_playback_path is None:
            return None
        saved = _in_use(server)
        if saved is None:
            return None
        live = [*host.queue, host.now_playing]
        return saved | {os.path.realpath(item) for item in live if item}
    except Exception:  # noqa: BLE001 - an unknown room state must keep every copy
        return None


# Not house_fetch's ".part", which it may be filling with the same film (#10740). It ends
# the same way, so whatever skips an unfinished copy skips this too.
UPLOAD_PART = ".upload.part"
_staged: set[str] = set()
_staged_lock = threading.Lock()  # held across "is it being written?" and the delete


@contextmanager
def staging(dest: Path) -> Iterator[Path]:
    """The temporary file an upload is cached through; clean-up leaves it alone meanwhile."""
    part = dest.with_name(dest.name + UPLOAD_PART)
    name = os.path.realpath(part)
    with _staged_lock:
        part.unlink(missing_ok=True)
        _staged.add(name)
    try:
        yield part
    finally:
        with _staged_lock:
            _staged.discard(name)


def _drop_leftover(path: Path) -> None:
    with _staged_lock:
        if os.path.realpath(path) not in _staged:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass  # the next clean-up tries again


def clear_leftovers(directory: Path) -> None:
    """Delete half-cached uploads a crash left. A copy from another computer is kept: it resumes."""
    try:
        found = [path for path in directory.iterdir() if path.name.endswith(UPLOAD_PART)]
    except OSError:
        return
    for path in found:
        _drop_leftover(path)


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
    """(copies removed, whether deletion still needs a later attempt)."""
    directory = cache_dir_for(server)
    if directory is None or fingerprint.valid_key(key) is None:
        return 0, False
    held = _in_use(server)
    if held is None:
        return 0, True
    import house_verify  # network-capable module: loaded on first use, not at startup
    removed, busy = 0, False
    try:
        for path in directory.iterdir():
            if not path.name.startswith(key[3:] + "."):  # type: ignore[index]
                continue
            if path.name.endswith(UPLOAD_PART):
                _drop_leftover(path)
                continue
            if path.name.endswith((".part", ".part" + house_verify.MARK)):
                continue  # a copy still arriving, and the note that all of it must be checked
            try:
                if os.path.realpath(path) in held:
                    busy = True
                    continue
                path.unlink(missing_ok=True)
                removed += 1
            except OSError:
                busy = True  # a temporarily inaccessible copy is still owed
    except FileNotFoundError:
        pass  # the cache directory is absent
    except OSError:
        busy = True  # enumeration failed; absence was not established
    return removed, busy


def forget(server, key: str | None) -> int:
    """Remove idle local copies; remember in-use or inaccessible copies for sweep."""
    removed, busy = _remove(server, key)
    if busy:
        remember(server, key)  # type: ignore[arg-type]
    return removed


def forgotten(server, key: str) -> bool:
    """Remove the local copies of ``key``; False while one is in use or could not be checked."""
    return not _remove(server, key)[1]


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
