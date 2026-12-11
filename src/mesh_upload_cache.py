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
        except BaseException:  # noqa: BLE001 - clean up the partial, then re-raise unchanged
            part.unlink(missing_ok=True)  # eviction skips .part files: never orphan one (#5935)
            raise
        promote_file(part, dest)
        return "cached"
    except (OSError, house_fetch.FetchError):
        return "unavailable"


def offer(server, path: object, *, limit: Callable[[], int] | None = None) -> threading.Thread | None:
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
            if outcome in {"full", "unavailable"}:
                _LOG.info("Upload not added to the mesh cache: %s", outcome)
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


def forget(server, key: str | None) -> int:
    """Remove this computer's cached copies of ``key``; returns how many went.

    A copy the queue or playback still uses is left for normal cache eviction,
    as is every copy when that state cannot be read: never pull a playing file.
    """
    directory = cache_dir_for(server)
    if directory is None or fingerprint.valid_key(key) is None:
        return 0
    held = _in_use(server)
    if held is None:
        return 0
    removed = 0
    try:
        for path in directory.glob(key[3:] + ".*"):  # type: ignore[index]
            if os.path.realpath(path) in held:
                continue
            path.unlink(missing_ok=True)
            removed += 1
    except OSError:
        pass
    return removed
