"""Background-cache an Upload-and-cast file into this computer's mesh cache (#5547).

Once an upload has finished arriving and its cast was accepted, ``offer`` puts
a copy in the mesh cache folder under the file's content key, off the request
thread. The copy is admitted only while it fits the Mesh cache size setting:
when it does not fit it is skipped, and nothing already cached is evicted for
it. A hard link is used when the folders share a filesystem, so the usual case
moves no bytes. ``forget`` removes that copy when the room deletes the upload.

A finished link download joins the same way (``link_delivery``, #9123), but is
always copied: a second hard link would fail the download's own single-link
check, so the next request for that source would fetch it again.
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
import task_runtime
from mesh_cache_forget import cache_dir_for, clear_leftovers, forget, staging, sweep, unremember  # noqa: F401
from store import promote_file

_LOG = logging.getLogger(__name__)
COPY_CHUNK = 1024 * 1024
MAX_WAITING = 8
_serial = threading.Lock()          # one background copy at a time
_waiting = threading.BoundedSemaphore(MAX_WAITING)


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
          disk_usage=shutil.disk_usage, link: bool = True) -> str:
    """Cache ``path`` under its content key; returns cached/present/full/unavailable."""
    import house_fetch  # network-capable module: loaded on first use, not at startup
    try:
        size = path.stat().st_size
        key = fingerprint.quick_hash(path)
        dest = house_fetch.cache_path(directory, key, path.suffix)
        stale = 0
        if dest.is_file():
            if dest.stat().st_size == size and fingerprint.quick_hash(dest) == key:
                return "present"
            stale = dest.stat().st_size  # a damaged copy is replaced, not trusted
        cache_privacy.ensure_private_directory(directory)
        clear_leftovers(directory)  # they would count against the limit below
        if size <= 0 or _held_bytes(directory) - stale + size > limit_bytes:
            return "full"
        with staging(dest) as part:
            try:
                try:
                    if link:
                        os.link(path, part)
                except OSError:
                    link = False
                if not link:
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


def offer(server, path: object, *, limit: Callable[[], int] | None = None,
          on_outcome: Callable[[str], None] | None = None,
          link: bool = True) -> threading.Thread | None:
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
                                (limit or cache_policy.configured_mesh_cache_bytes)(), link=link)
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


def link_delivery(server) -> Callable:
    """The ``LinkJobs`` delivery callback: queue a finished download, then cache it."""
    def deliver(owner, path, cast=None) -> None:
        # The room's authenticated queue authority; casts only for "Cast now" (#8641).
        server.dispatch("queue_add", {"path": str(path), "name": Path(path).name,
                                      "_portal_source": "link", **({"_portal_link_cast": cast} if cast else {}),
                                      "_portal_auth_key": owner})
        offer(server, path, link=False)  # only once the queue accepted it, as for an upload
    return deliver


NOTE_LIMIT = 256
_NOTES = {"full": "not cached: mesh cache full",
          "unavailable": "not cached: mesh cache unavailable"}


def note_outcome(server, upload_id: object, outcome: str) -> None:
    """Remember that an upload was left out (cache full or unavailable) (bounded)."""
    if not isinstance(upload_id, str):
        return
    notes = server.__dict__.setdefault("mesh_cache_notes", {}) if hasattr(server, "__dict__") else None
    if notes is None:
        return
    if outcome in _NOTES:
        while len(notes) >= NOTE_LIMIT:
            notes.pop(next(iter(notes)), None)
        notes[upload_id] = outcome
    else:
        notes.pop(upload_id, None)


def row_note(server, upload_id: object) -> str:
    """Plain-words Media pane note for an upload that was not cached, or ''."""
    notes = getattr(server, "mesh_cache_notes", None)
    if not isinstance(notes, dict):
        return ""
    outcome = notes.get(upload_id)
    return _NOTES.get(outcome, "") if isinstance(outcome, str) else ""


def key_of(path: object) -> str | None:
    """The content key of a stored upload, read before it is deleted."""
    try:
        return fingerprint.quick_hash(Path(path))  # type: ignore[arg-type]
    except (OSError, TypeError):
        return None
