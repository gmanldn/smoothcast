"""Background-cache an Upload-and-cast file into this computer's mesh cache (#5547).

Once an upload has finished arriving and its cast was accepted, ``offer`` puts
a copy in the mesh cache folder under the file's content key, off the request
thread. The copy is admitted only while it fits the Mesh cache size setting:
when it does not fit it is skipped, and nothing already cached is evicted for
it. A hard link is used when the folders share a filesystem, so the usual case
moves no bytes. ``forget`` removes that copy when the room deletes the upload.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
import shutil
import threading
from typing import Callable

import cache_policy
import cache_privacy
import error_log
import fingerprint
import room_checkpoint
import task_runtime
from store import promote_file

_LOG = logging.getLogger(__name__)
COPY_CHUNK = 1024 * 1024
MAX_WAITING = 8
_serial = threading.Lock()          # one background copy at a time
_waiting = threading.BoundedSemaphore(MAX_WAITING)


def cache_dir_for(server) -> Path | None:
    library = getattr(server, "library_browser", None)
    directory = getattr(library, "cache_dir", None)
    return Path(directory) if directory is not None else None


def _held_bytes(directory: Path) -> int:
    total = 0
    for path in directory.glob("*"):
        try:
            if path.is_file():
                total += path.lstat().st_size
        except OSError:
            continue
    return total


def store(path: Path, directory: Path, limit_bytes: int, *,
          disk_usage=shutil.disk_usage) -> str:
    """Cache ``path`` under its content key; returns cached/present/full/unavailable."""
    import house_fetch  # network-capable module: loaded on first use, not at startup
    try:
        size = path.stat().st_size
        key = fingerprint.quick_hash(path)
        dest = house_fetch.cache_path(directory, key, path.suffix)
        if dest.is_file() and dest.stat().st_size == size:
            return "present"
        cache_privacy.ensure_private_directory(directory)
        if size <= 0 or _held_bytes(directory) + size > limit_bytes:
            return "full"
        part = dest.with_name(dest.name + ".part")
        part.unlink(missing_ok=True)
        try:
            os.link(path, part)
        except OSError:
            if disk_usage(directory).free < size + house_fetch.MIN_FREE_BYTES:
                return "full"
            with open(path, "rb") as source, open(part, "wb") as target:
                os.chmod(part, 0o600)
                while chunk := source.read(COPY_CHUNK):
                    target.write(chunk)
        if part.stat().st_size != size or fingerprint.quick_hash(part) != key:
            part.unlink(missing_ok=True)
            return "unavailable"
        promote_file(part, dest)
        return "cached"
    except (OSError, house_fetch.FetchError):
        return "unavailable"


def offer(server, path: object, *, limit: Callable[[], int] | None = None,
          on_outcome: Callable[[str], None] | None = None) -> threading.Thread | None:
    """Cache a finished upload in the background; never blocks or raises."""
    directory = cache_dir_for(server)
    if directory is None or not isinstance(path, (str, os.PathLike)):
        return None
    if not _waiting.acquire(blocking=False):
        return None  # enough copies already waiting; this one is simply not cached

    def run(_scope: task_runtime.Scope) -> None:
        try:
            with _serial:
                outcome = store(Path(path), directory,
                                (limit or cache_policy.configured_mesh_cache_bytes)())
            if outcome in {"cached", "present"}:
                unremember(server, key_of(path))
            if outcome in {"full", "unavailable"}:
                _LOG.info("Upload not added to the mesh cache: %s", outcome)
            if on_outcome is not None:
                on_outcome(outcome)
        except Exception:  # noqa: BLE001 - caching is a convenience beside the cast
            error_log.log_throttled("mesh.upload_cache", "Upload could not be copied into the mesh cache",
                                    code="network.mesh_cleanup_failed")
        finally:
            _waiting.release()

    runtime = task_runtime.shared()
    worker = runtime.spawn_daemon("mesh-upload-cache", runtime.scope(), run, thread_name="mesh-upload-cache")
    if worker is None:
        _waiting.release()  # the runtime is closing: this copy is simply not cached
    return worker


NOTE_LIMIT = 256


def note_outcome(server, upload_id: object, outcome: str) -> None:
    """Remember that an upload was left out because the cache is full (bounded)."""
    if not isinstance(upload_id, str):
        return
    notes = server.__dict__.setdefault("mesh_cache_notes", {}) if hasattr(server, "__dict__") else None
    if notes is None:
        return
    if outcome == "full":
        while len(notes) >= NOTE_LIMIT:
            notes.pop(next(iter(notes)), None)
        notes[upload_id] = "full"
    else:
        notes.pop(upload_id, None)


def row_note(server, upload_id: object) -> str:
    """Plain-words Media pane note for an upload that was not cached, or ''."""
    notes = getattr(server, "mesh_cache_notes", None)
    if isinstance(notes, dict) and notes.get(upload_id) == "full":
        return "not cached: mesh cache full"
    return ""


def key_of(path: object) -> str | None:
    """The content key of a stored upload, read before it is deleted."""
    try:
        return fingerprint.quick_hash(Path(path))  # type: ignore[arg-type]
    except (OSError, TypeError):
        return None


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


def _remember(server, key: str) -> None:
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
        _remember(server, key)  # type: ignore[arg-type]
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
