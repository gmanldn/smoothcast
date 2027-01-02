"""Delete finished guest uploads overnight unless they are still in Up Next (#10057).

This deletes people's files, so every uncertainty keeps the file. Only an upload with a
valid guest marker is considered. The marker is written once a guest upload is finished
and accepted; host, storage-only, unmarked and older uploads never get one. It outlives
the upload's sidecar, which goes after seven days or when the guest is signed out.

A file goes only after an hourly check saw it unused before the latest 04:00 local time
and it is still unused now. Callers hold the upload manager's lock, so no queue pin or
new transfer can appear between the last check and the removal.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
import time

import error_log
import fingerprint
import growing_http
from portal_upload_names import UploadError, _safe_name
import room_checkpoint
import room_journal
import store

NIGHT_HOUR = 4
SERVED_SECONDS = 2 * 60 * 60  # a phone or laptop that played it this recently may still be watching
_SUFFIX = ".guest.json"
_VERSION = 1
_MAX_BYTES = 8192
_served_lock = threading.Lock()
_ID = re.compile(r"[A-Za-z0-9_-]{32}\Z")


def marker_path(root: Path, upload_id: str) -> Path:
    return root / f".{upload_id}{_SUFFIX}"


def last_night(now: float) -> float:
    """The latest 04:00 local time at or before ``now``."""
    day = time.localtime(now)
    for back in (0, 1):
        at = time.mktime((day.tm_year, day.tm_mon, day.tm_mday - back, NIGHT_HOUR, 0, 0, 0, 0, -1))
        if at <= now:
            return at
    return now - 86400


def _write(root: Path, row: dict) -> None:
    store.replace_bytes(marker_path(root, row["id"]),
                        json.dumps(row, separators=(",", ":"), ensure_ascii=True).encode("ascii"))


def mark(root: Path, upload) -> None:
    """Record that a finished, accepted upload came from a guest. A failure only keeps the file."""
    if upload.guest_upload is not True or upload.storage_only or not upload.receipt_saved:
        return
    try:
        if not os.path.lexists(marker_path(root, upload.upload_id)):
            _write(root, {"version": _VERSION, "id": upload.upload_id, "name": upload.name,
                          "size": upload.size, "free_since": None})
    except (OSError, ValueError):
        error_log.log_throttled("Guest upload marker failed", "A guest upload could not be marked",
                                code="upload.retention_sweep_failed")


def note_key(root: Path, path: Path) -> None:
    """Before the 14-day rule deletes ``path``, record which mesh cache copy is then owed (#10563).

    Raises OSError when the key cannot be saved: the caller keeps the file and tries again later.
    """
    row = _read(marker_path(root, path.stem))
    if row is not None and fingerprint.valid_key(row.get("key")) is None:
        _write(root, {**row, "key": fingerprint.quick_hash(path)})


@contextmanager
def serving(manager, path):
    """Note that a browser in this room is being sent ``path``, from start to finish."""
    upload_id = Path(path).stem
    if manager is None or not _ID.fullmatch(upload_id):
        yield
        return
    with _served_lock:
        row = manager.served.setdefault(upload_id, [0, 0.0])
        row[0] += 1
    try:
        yield
    finally:
        with _served_lock:
            row[0] -= 1
            row[1] = manager._clock()


def _recently_served(manager, upload_id: str, now: float) -> bool:
    with _served_lock:
        for key, (streams, last) in list(manager.served.items()):
            if not streams and now - last >= SERVED_SECONDS:
                del manager.served[key]
        return upload_id in manager.served


def _read(path: Path) -> dict | None:
    """The marker's checked contents, or None when anything about it is doubtful."""
    upload_id = path.name[1:-len(_SUFFIX)]
    if not _ID.fullmatch(upload_id):
        return None
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_size > _MAX_BYTES:
            return None
        row = json.loads(path.read_text(encoding="ascii"))
        if (not isinstance(row, dict) or type(row.get("version")) is not int or row["version"] != _VERSION
                or row.get("id") != upload_id or type(row.get("size")) is not int or row["size"] <= 0):
            return None
        free = row.get("free_since")
        if free is not None and (type(free) not in (int, float) or not math.isfinite(free)):
            return None
        _safe_name(row.get("name"))
        return row
    except (OSError, ValueError, RecursionError, UploadError):
        return None


def _names(values) -> set[str]:
    """Upload ids named by queue entries, under the entry's own name and its real one."""
    found = set()
    for value in values:
        if isinstance(value, (str, os.PathLike)):
            found.update((Path(value).stem, Path(os.path.realpath(value)).stem))
    return found


def _queued(manager) -> set[str] | None:
    """Everything in the live queue or the saved one; None when either is unknown."""
    if manager.live_queue is None or manager._checkpoint is None:
        return None
    try:
        saved = room_checkpoint.load_checkpoint(manager._checkpoint)
        if saved.error is not None:
            return None
        # Raw entries too: an unreadable queued file is left out of ``items``.
        raw = (saved.payload or {}).get("items") or []
        recorded: list[str] | None = []
        if saved.journaled:  # the journal, not the saved copy, is then the real queue
            recorded = room_journal.peek_items(manager._checkpoint.with_name(room_journal.JOURNAL_NAME))
            if recorded is None:
                return None
        return _names([*manager.live_queue(), *saved.items, *raw, *recorded])
    except Exception:  # noqa: BLE001 - an unknown queue must keep every file
        return None


def _settled(manager, upload_id: str, upload) -> bool:
    """Whether the transfer is over. The caller holds ``upload.lock`` when it is tracked."""
    if any(growing_http.is_arriving(manager._partial_path(upload_id, storage_only=kind))
           for kind in (False, True)):
        return False
    if upload is None:
        # A sidecar without a tracked upload is one recovery could not settle.
        return not any(os.path.lexists(manager._metadata_path(upload_id, storage_only=kind))
                       for kind in (False, True))
    # "active" stays set after an early cast ends; the playback pin covers a live one.
    return (upload.guest_upload is True and not upload.storage_only and not upload.cancelled
            and upload.receipt_saved and upload.cast_submitted and not upload.dispatch_pending
            and upload.complete_path is not None and upload.directory_synced
            and upload.committed == upload.size and upload.early_cast != "requested")


def _upload_files(manager, upload_id: str, suffix: str) -> list[Path]:
    return [manager.root / f"{upload_id}{suffix}", manager._partial_path(upload_id),
            manager._partial_path(upload_id, storage_only=True)]


def _paths(manager, row: dict) -> list[Path]:
    """Every name the upload's bytes can have in the upload folder."""
    _name, suffix, _audio = _safe_name(row["name"])
    return _upload_files(manager, row["id"], suffix)


def _files(manager, row: dict) -> list[Path] | None:
    """The upload's present files, or None when any is not plainly this finished upload."""
    present = []
    for path in _paths(manager, row):
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_size != row["size"]:
            return None
        present.append(path)
    return present


def _still_shared(manager, row: dict, key: str) -> bool:
    """Whether another upload still here has the same film, so also the same mesh cache copy.

    The files decide: the 14-day rule leaves its uploads listed. Any doubt keeps the copy.
    """
    try:
        for record in manager._media_catalogue().list():
            if record.media_id == row["id"] or record.byte_length != row["size"]:
                continue
            _name, suffix, _audio = _safe_name(record.display_name, allow_other=True)
            for path in _upload_files(manager, record.media_id, suffix):
                try:
                    if fingerprint.quick_hash(path) == key:
                        return True
                except FileNotFoundError:
                    continue
    except (OSError, ValueError, sqlite3.Error, UploadError):
        return True
    return False


def _copies_forgotten(manager, row: dict) -> bool:
    """Whether neither the mesh cache nor the browser conversions keep a deleted upload's film.

    A copy in use, or shared with another upload, waits and does not hold up the other kind.
    The marker stays meanwhile, so the copy still goes after the last such upload.
    """
    key = fingerprint.valid_key(row.get("key"))
    cached = (key is None or manager.forget_copy is None
              or not _still_shared(manager, row, key) and manager.forget_copy(key))
    converted = manager.forget_prepared is None or manager.forget_prepared(_paths(manager, row))
    return cached and converted


def _tidy_one(manager, path: Path, row: dict, held: set[str], now: float) -> None:
    upload_id = row["id"]
    upload = manager._uploads.get(upload_id)
    if upload is not None and not upload.lock.acquire(blocking=False):
        return
    try:
        if upload_id in held or not _settled(manager, upload_id, upload):
            if row["free_since"] is not None:
                _write(manager.root, {**row, "free_since": None})
            return
        present = _files(manager, row)
        if present is None:
            return
        if not present:
            if upload is None and _copies_forgotten(manager, row):
                path.unlink(missing_ok=True)  # already deleted another way
            return
        if row["free_since"] is None or row["free_since"] > now:
            _write(manager.root, {**row, "free_since": now})
            return
        if row["free_since"] >= last_night(now):
            return
        record = manager._media_catalogue().get(upload_id)
        if record is None or record.byte_length != row["size"]:
            return
        # Playback does not take the manager's lock, and earlier removals take time: ask again.
        queued, playing = _queued(manager), manager._active_playback_pin()
        if queued is None or playing is None or upload_id in queued | playing | manager._pending_queue_pins:
            return
        if _recently_served(manager, upload_id, now):
            return
        _name, suffix, _audio = _safe_name(row["name"])
        # The mesh cache holds the same film under its content key. Record that key first:
        # once the upload has gone, a restart could not work out which copy is still owed.
        row = {**row, "key": fingerprint.quick_hash(present[0])}
        _write(manager.root, row)
        manager._remove_idle_media(upload_id, row["name"], suffix, upload)
        if _copies_forgotten(manager, row):
            path.unlink(missing_ok=True)  # last, so a failed delete is retried
    finally:
        if upload is not None:
            upload.lock.release()


def sweep(manager, held: frozenset[str]) -> None:
    """One hourly pass. ``held`` is the manager's own queue, playback and pending pins."""
    if manager._active_playback_path is None:
        return
    queued = _queued(manager)
    if queued is None:
        return
    root = manager.root
    try:
        if not stat.S_ISDIR(root.lstat().st_mode):
            return
        for upload in list(manager._uploads.values()):
            mark(root, upload)
        paths = sorted(root.glob(f".*{_SUFFIX}"))
    except OSError:
        return
    now = manager._clock()
    for path in paths:
        row = _read(path)
        if row is None:
            continue
        try:
            _tidy_one(manager, path, {"free_since": None, **row}, queued | held, now)
        except (OSError, ValueError, sqlite3.Error, UploadError):
            error_log.log_throttled("Guest upload tidy failed",
                                    "A guest upload could not be deleted; it will be tried again",
                                    code="upload.retention_sweep_failed")
