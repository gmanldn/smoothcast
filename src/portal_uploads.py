"""Private, bounded-buffer staging for files uploaded through the LAN portal."""
from __future__ import annotations

import paths
from dataclasses import dataclass, field
import guest_messages
import hashlib
import hmac
import json
import math
import errno
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import stat
import threading
import time
from typing import BinaryIO, Callable

import cache_privacy
import early_cast_policy
import error_log
import growing_http
import media_catalogue
import mp4_index
from portal_upload_identity import (  # noqa: F401 - re-exported
    FINGERPRINT_SAMPLE_BYTES, _SAMPLE_FINGERPRINT, _cached_content_stat, _content_stat, sampled_fingerprint)
from portal_upload_names import AUDIO_SUFFIXES, VIDEO_SUFFIXES, UploadError, _safe_name  # noqa: F401
from portal_upload_mp4 import (  # noqa: F401
    _Mp4IndexCursor, _mp4_index_at_front, _mp4_index_state, _mp4_tail_index_layout)
from portal_upload_sidecar import discard_examined_sidecar, sidecar_identity
import queue_holds
import store
import task_runtime
import update_admission
from portal_upload_activity import (
    _room_transfer_id, upload_summary, room_queue_receipts as project_queue_receipts,
    room_transfers as project_room_transfers,
    format_portal_activity, stale_early_casts,  # noqa: F401 - re-exported
)

# Larger HTTP chunks amortise request and sync costs while 64 KiB reads keep RAM bounded.
# Coalesced durable checkpoint: fsync every N bytes or T seconds instead of per chunk.
# Bytes between committed and received are volatile until the next checkpoint.
# Windows opens os.open() descriptors in text mode, which rewrites every 0x0A byte
# to 0x0D 0x0A and corrupts raw uploads; POSIX has no such flag (#2142).
_O_BINARY = getattr(os, "O_BINARY", 0)

CHUNK_SIZE = 8 * 1024 * 1024
READ_SIZE = 64 * 1024
MIN_CHUNK_SIZE = 1024 * 1024
CHUNK_TARGET_SECONDS = 2.0
CHECKPOINT_BYTES = 16 * 1024 * 1024
CHECKPOINT_SECONDS = 5.0
MAX_UPLOAD_BYTES = (1 << 53) - 1  # Match exact integer range of the browser File API.
MAX_AUDIO_UPLOAD_BYTES = 512 * 1024 * 1024
MAX_AUDIO_DURATION_SECONDS = 24 * 60 * 60
MAX_ACTIVE_UPLOADS = 3
MIN_FREE_BYTES = 512 * 1024 * 1024
PARTIAL_TTL_SECONDS = 7 * 24 * 60 * 60
# An upload that has not sent bytes for this long no longer holds the Play now lane.
CAST_LANE_IDLE_SECONDS = 120
# Finished uploads unused for this long are reclaimed unless queued or playing;
# the catalogue then reports the record unavailable (see completed_media).
COMPLETED_TTL_SECONDS = 14 * 24 * 60 * 60
# Long-running hosts never restart, so the TTL is evaluated while serving rather
# than only at start-up. Checking hourly bounds work while expiring promptly.
SWEEP_INTERVAL_SECONDS = 60 * 60
_UPLOAD_STEM = re.compile(r"[A-Za-z0-9_-]{32}")
_UPLOAD_META_SUFFIX = ".upload.json"
_UPLOAD_META_VERSION = 1
_STORAGE_META_VERSION = 2  # old readers must not recover this as a queue upload
_STORAGE_META_SUFFIX = ".storage.json"
_STORAGE_PARTIAL_SUFFIX = ".storage-partial"


ANNOUNCE_TTL_SECONDS = 15 * 60
ANNOUNCE_MAX = 100
ANNOUNCE_MAX_OWNERS = 256
# Start casting while a large upload is still arriving, once this much is
# buffered. FFmpeg transcodes with ``-readrate``, so on a LAN the transfer
# stays well ahead of playback and never catches the end of the file.
EARLY_CAST_MIN_BYTES = early_cast_policy.FLOOR_BYTES
# Retry transient receiver contention at a bounded rate, not a bounded
# number of chunks: a fast LAN must not exhaust the playback opportunity.
EARLY_CAST_RETRY_INTERVAL = 0.5
# How long a tail-index MP4 waits for the uploader's range channel before the full copy is used (#7784).
EARLY_CAST_INDEX_WAIT = 10.0
# ...but stop replaying Cast Now after this many refusals: a lasting preflight
# failure (no receiver, target changed) falls back to the finished file (#2407).
EARLY_CAST_MAX_TRANSIENT_RETRIES = 20
# Filesystems without hard links (exFAT/FAT32, some SMB mounts) (#2406).
_NO_HARDLINK_ERRNOS = frozenset(getattr(errno, name) for name in
                                ("EPERM", "EOPNOTSUPP", "ENOTSUP", "ENOSYS", "EXDEV", "EMLINK")
                                if hasattr(errno, name))
_EARLY_CAST_SUFFIXES = frozenset({".mkv", ".ts", ".webm", ".mpeg", ".mpg"})
_INDEXED_SUFFIXES = frozenset({".mp4", ".m4v", ".mov"})
_CONTENT_RANGE = re.compile(r"bytes ([0-9]{1,13})-([0-9]{1,13})/([0-9]{1,13})\Z")
_UPLOAD_ID = re.compile(r"[A-Za-z0-9_-]{32}\Z")
_SESSION_OWNER_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z")
# At most this many stored files wait for a background SHA-256 re-check.
MAX_PENDING_VERIFICATIONS = 16


def is_progressively_castable(name: str, path: Path) -> bool:
    """Whether an incomplete file can start casting before it is fully received.

    Streamable containers keep their headers at the front, so FFmpeg can begin
    reading while the upload continues. Indexed MP4/MOV files qualify only when
    the ``moov`` index precedes the media data (a faststart/progressive file).
    """
    suffix = Path(name).suffix.lower()
    if suffix in _EARLY_CAST_SUFFIXES:
        return True
    if suffix in _INDEXED_SUFFIXES:
        return _mp4_index_at_front(path)
    return False


def negotiate_chunk_size(rtt_ms: object = None, throughput_bps: object = None) -> int:
    """Bounded chunk size from optional client link hints.

    Aims for about two seconds (or 20 round trips, if longer) of transfer per
    chunk so slow links retry cheaply and high-latency links amortise request
    overhead. Missing, invalid or hostile hints give the conservative default;
    the result never exceeds CHUNK_SIZE (the append limit) or drops below 1 MiB.
    """
    def _num(value: object) -> float | None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value) if 0 < value < 1e12 else None
    rate = _num(throughput_bps)
    if rate is None:
        return CHUNK_SIZE
    rtt = _num(rtt_ms)
    seconds = max(CHUNK_TARGET_SECONDS, 20 * rtt / 1000.0 if rtt is not None else 0.0)
    size = int(rate / 8 * seconds) // READ_SIZE * READ_SIZE
    return max(MIN_CHUNK_SIZE, min(CHUNK_SIZE, size))


def default_upload_root() -> Path:
    cache = os.environ.get("XDG_CACHE_HOME") or str(paths.home() / ".cache")
    default = Path(cache) / paths.APP_DIR / "portal-uploads"
    # Resolve the choice when a new UploadManager is created. Existing
    # managers keep their root, so in-flight uploads and growing-file readers
    # remain attached to the directory they started in.
    import storage_folder
    selected = storage_folder.configured(Path(__file__).resolve().parents[1])
    return selected / "portal-uploads" if selected is not None else default


# Closed telemetry vocabulary for early-cast admission (#7784): never media identifiers.
EARLY_CAST_REASONS = frozenset({
    "front_index_ready", "awaiting_range_channel", "tail_index_admitted", "no_range_session",
    "map_invalid", "no_front_index", "receiver_declined", "below_floor", "no_rate", "too_slow",
    "transfer_complete"})


@dataclass
class _Upload:
    upload_id: str
    owner: str
    name: str
    suffix: str
    size: int
    partial_path: Path
    client: str = ""
    created_at: float = 0.0
    last_at: float = 0.0
    last_progress: float = 0.0
    # Rate window starts at the first actual append, not browser preparation.
    transfer_started_at: float | None = None
    transfer_started_offset: int = 0
    cancelled: bool = False
    received: int = 0
    committed: int = 0
    complete_path: Path | None = None
    cast_submitted: bool = False
    dispatch_pending: bool = False
    dispatch_queue_only: bool | None = None
    receipt_saved: bool = False
    # "idle" -> ["awaiting_index" ->] "requested" -> "active"/"declined"; early casting state.
    early_cast: str = "idle"
    early_retry_at: float = 0.0
    early_retries: int = 0
    early_source: growing_http.PartialFile | None = field(default=None, repr=False, compare=False)
    mp4_index_cursor: _Mp4IndexCursor = field(default_factory=_Mp4IndexCursor)
    # Validated browser box map (#7784); mp4_index.UNUSABLE when absent or invalid.
    index_plan: mp4_index.IndexPlan = mp4_index.UNUSABLE
    tail_index: bool = False
    # Fixed vocabulary, never media identifiers (#7784): see EARLY_CAST_REASONS.
    early_cast_reason: str = ""
    index_wait_started: float = 0.0
    keep_partial: bool = False
    queue_only: bool = False
    storage_only: bool = False
    guest_upload: bool = False
    expected_sha256: str | None = None
    queue_reason: str = ""
    audio_only: bool = False
    recovered: bool = False
    cast_target: str | None = None
    batch_index: int = 0
    batch_total: int = 0
    media_validated: bool = False
    # A successful rename and directory fsync are separate steps. If fsync
    # fails, retain the final path and retry durability without re-uploading.
    directory_synced: bool = False
    media_digest: str | None = None
    media_catalogued: bool = False
    recovered_final_digest: str | None = None
    # Stat identity taken when ``media_digest`` (full SHA-256) was verified
    # against these exact bytes; reuse requires the file still matches it.
    verified_stat: tuple[int, int, int] | None = None
    verify_failed: bool = False
    sample_fingerprint: str | None = None
    # Last monotonic time a durable checkpoint was taken; bounds staleness.
    last_checkpoint: float = 0.0
    lock: threading.Lock = field(default_factory=threading.Lock)
    progress_changed: threading.Condition = field(default_factory=threading.Condition, repr=False)
    # A failed metadata publication can leave either durable offset on disk.
    # Preserve the fsynced suffix until the old checkpoint is durably restored.
    checkpoint_uncertain: bool = False


def _cancel_progress(upload: _Upload) -> None:
    """Publish cancellation and wake any growing-file consumer immediately."""
    with upload.progress_changed:
        upload.cancelled = True
        upload.progress_changed.notify_all()


def _update_draining():
    raise UploadError(503, "SmoothCast is restarting for an update. Retry shortly.")


class UploadManager:
    """Sequential, resumable uploads written directly to private disk files.

    Requests are consumed in 64 KiB reads. Bytes are acknowledged as received
    immediately but only become durable at coalesced checkpoints (bounded by
    bytes or time). A disconnected chunk is truncated back to its starting
    committed offset, so a browser can safely retry it. After a crash, resume
    from the last committed (fsynced) offset, never from volatile bytes.
    """

    def __init__(self, root: Path | None = None, *, disk_usage=shutil.disk_usage,
                 clock=time.time, early_cast_min_bytes: int = EARLY_CAST_MIN_BYTES,
                 checkpoint: Path | None = None,
                 active_playback_path: Callable[[], object] | None = None) -> None:
        self.root = Path(root or default_upload_root())
        # Explicit staging roots (tests/isolated rooms) must not inherit the
        # host room checkpoint unless their caller supplies it.
        self._checkpoint = (Path(checkpoint) if checkpoint is not None else
                            paths.config_dir() / "room-checkpoint.json" if root is None else None)
        cache_privacy.ensure_private_directory(self.root)
        self._disk_usage = disk_usage
        self._clock = clock
        self._early_cast_min_bytes = max(0, int(early_cast_min_bytes))
        self._active_playback_path = active_playback_path
        # The room's Up Next as it is now. Without it no guest upload is tidied (#10057).
        self.live_queue: Callable[[], list[str]] | None = None
        self.served: dict[str, list] = {}  # upload id -> [open streams, last served] (#10057)
        # Set by the room server: remove the mesh cache's copy of a content key; False while owed.
        self.forget_copy: Callable[[str], bool] | None = None
        # Likewise the browser copies converted from these deleted files (#10559).
        self.forget_prepared: Callable[[list[Path]], bool] | None = None
        # receiving(event, path, title, size): 'add' at create, 'drop' on cancel/expiry.
        self._receiving: Callable[[str, Path, str, int], None] | None = None
        self._uploads: dict[str, _Upload] = {}
        # Queue additions acquire these pins before publishing a path to the
        # queue. They remain until the queue checkpoint is durable.
        self._pending_queue_pins: set[str] = set()
        # owner key -> (expires_at, [{name,size,audio,queue}]) for files a guest
        # has chosen but not yet reserved, so the whole batch is visible.
        self._announced: dict[str, tuple[float, list[dict]]] = {}
        self._lock = threading.RLock()
        # One background worker re-hashes stored files whose SHA-256 identity
        # was not verified by this process (recovered receipts) (#4014).
        self._verify_lock = threading.Condition()
        self._verify_pending: list[str] = []
        self._verify_thread: threading.Thread | None = None
        self._verify_scope: task_runtime.Scope | None = None
        self._closed = False
        self._media_catalogue_lock = threading.Lock()
        self._media_catalogue_instance: media_catalogue.MediaCatalogue | None = None
        self._last_sweep = 0.0
        self._sweep_thread: threading.Thread | None = None
        self.sweep_stale(force=True)
        self._recover_uploads()

    def _media_catalogue(self) -> media_catalogue.MediaCatalogue:
        """Open the private per-upload-root catalogue without resetting it."""
        with self._media_catalogue_lock:
            if self._media_catalogue_instance is not None:
                return self._media_catalogue_instance
            path = self.root / ".media-catalogue.sqlite3"
            catalogue = media_catalogue.MediaCatalogue(path)
            if not path.exists():
                try:
                    catalogue.create()
                except FileExistsError:
                    pass  # Another process created it; validate below.
            catalogue.get("catalogue-probe")  # Validates an existing schema; never migrates silently.
            self._media_catalogue_instance = catalogue
            return catalogue

    def _persist_media_record(self, upload: _Upload, state: str) -> None:
        """Persist only verified content with an opaque local location key."""
        try:
            catalogue = self._media_catalogue()
            if upload.media_digest is None:
                raise UploadError(409, "Upload bytes have not been verified")
            existing = catalogue.get(upload.upload_id)
            identity = (upload.media_digest, upload.size, upload.name, upload.upload_id)
            if existing is not None:
                saved = (existing.digest, existing.byte_length, existing.display_name,
                         existing.location_key)
                if identity != saved:
                    raise UploadError(409, "Upload identity changed before catalogue commit")
                if existing.state == "published" and state == "verified":
                    return  # Retry after a durable publish must never move it backwards.
            catalogue.put(media_catalogue.MediaRecord(
                upload.upload_id, upload.media_digest, upload.size,
                upload.name, state, upload.upload_id))
        except UploadError:
            raise
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise UploadError(507, "The host could not save the media catalogue") from exc

    def completed_media(self) -> list[dict]:
        """List verified published uploads that still match their saved identity.

        This is an inventory for an explicit host action. It does not mutate the
        queue or start playback. Callers must revalidate the returned path and
        identity at the point they add it to another subsystem.
        """
        try:
            catalogue = self._media_catalogue()
            records = catalogue.list(state="published")
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise UploadError(507, "The host could not read the media catalogue") from exc

        completed = []
        for record in records:
            if record.location_key != record.media_id:
                continue
            try:
                _, suffix, _ = _safe_name(record.display_name)
                path = self.root / f"{record.location_key}{suffix}"
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode):
                    digest, length = None, None
                else:
                    digest, length = media_catalogue.MediaCatalogue.digest_file(path)
            except FileNotFoundError:
                digest, length = None, None
            except ValueError:
                digest, length = None, None
            except OSError:
                continue

            if digest != record.digest or length != record.byte_length:
                try:
                    catalogue.put(media_catalogue.MediaRecord(
                        record.media_id, record.digest, record.byte_length,
                        record.display_name, "unavailable", record.location_key))
                except (OSError, ValueError, sqlite3.Error) as exc:
                    raise UploadError(507, "The host could not update media availability") from exc
                continue
            completed.append({
                "id": record.media_id,
                "name": record.display_name,
                "size": record.byte_length,
                "path": path,
            })
        return completed

    def reusable(self, owner: str, size: int) -> list[tuple[str, Path | None]]:
        """The caller's own finished uploads of exactly ``size`` bytes (#1244).

        Index-only: no disk or digest work, so the pre-upload existence check
        stays fast. ``(upload_id, path)``; path is None for a receipt whose
        final file is not recorded. Never lists another owner's uploads and
        omits revoked (cancelled) ones.
        """
        if not isinstance(owner, str) or not owner or type(size) is not int:
            return []
        owner_key = hashlib.sha256(owner.encode("utf-8")).hexdigest()
        with self._lock:
            rows = list(self._uploads.values())
        found = []
        for upload in rows:
            if (upload.size != size or upload.cancelled or upload.complete_path is None
                    or not hmac.compare_digest(upload.owner, owner_key)):
                continue
            found.append((upload.upload_id, upload.complete_path))
        return found

    def _sweep_due(self, now: float) -> bool:
        """An hour has passed, or the clock was set back: waiting for it to catch up could take years."""
        return not 0 <= now - self._last_sweep < SWEEP_INTERVAL_SECONDS

    def sweep_stale(self, *, force: bool = False) -> None:
        """Reclaim finished uploads unused for two weeks and abandoned partials.

        A portal host can run for weeks, so the TTL is re-evaluated while it
        serves instead of only at start-up. ``force`` bypasses the hourly limit.
        """
        now = self._clock()
        if not force and not self._sweep_due(now):
            return
        if not self._lock.acquire(blocking=False):
            return  # an upload holds the lock; retry on a later request
        try:
            self._last_sweep = now
            pinned = self._checkpoint_pins()
            active = self._active_playback_pin()
            if pinned is None or active is None:
                return  # uncertain queue or playback ownership must not delete media
            # Expire tracked transfers using their own activity/ownership,
            # not filesystem timestamps (a paused decoder may not touch disk).
            self._expire_uploads()
            pinned = pinned | active | frozenset(self._pending_queue_pins)
            # Verified and published catalogue records survive age-only sweeps,
            # including a completed progressive source with no hard-link alias.
            retained = self._catalogue_pins()
            if retained is not None:
                self._remove_expired_partials(pinned | retained)
                # Every finished upload is published to the catalogue, so a
                # catalogue pin would exempt all of them forever. Completed
                # files age out unless a queue, playback or pending pin holds them.
                self._remove_stale_completed(pinned)
                import guest_upload_tidy  # first use: keep it off the start-up import path
                guest_upload_tidy.sweep(self, pinned)
        finally:
            self._lock.release()

    def sweep_stale_soon(self) -> None:
        """Run the hourly sweep off the caller's thread; at most one sweep in flight.

        A sweep lists the upload directory and the media catalogue, so on a big
        library it takes hundreds of milliseconds. The request path only checks
        the clock and hands the work to a background thread.
        """
        if not self._sweep_due(self._clock()):
            return
        with self._verify_lock:
            if self._closed or (self._sweep_thread is not None and self._sweep_thread.is_alive()):
                return
            runtime = task_runtime.shared()

            def run(_scope: task_runtime.Scope) -> None:
                try:
                    self.sweep_stale()
                except Exception:  # noqa: BLE001 - retention never blocks a request
                    error_log.log_throttled("Portal upload retention sweep failed",
                                            "Portal upload retention sweep failed",
                                            code="upload.retention_sweep_failed")
            self._sweep_thread = runtime.spawn_daemon(
                "upload-sweep", runtime.scope(), run, thread_name="upload-sweep")

    def wait_for_sweep(self, timeout: float = 5.0) -> bool:
        """Test/diagnostic hook: wait for an in-flight background sweep."""
        thread = self._sweep_thread
        if thread is not None:
            thread.join(timeout)
            return not thread.is_alive()
        return True

    def _catalogue_pins(self) -> frozenset[str] | None:
        """Fail closed on an unreadable catalogue; never rehash media in a sweep."""
        path = self.root / ".media-catalogue.sqlite3"
        try:
            path.lstat()
        except FileNotFoundError:
            return frozenset()
        except OSError:
            return None
        try:
            catalogue = self._media_catalogue()
            return frozenset(record.location_key
                             for state in ("verified", "published")
                             for record in catalogue.list(state=state)
                             if record.location_key == record.media_id)
        except (OSError, ValueError, sqlite3.Error, UploadError):
            return None

    def transfers_active(self) -> bool:
        """Fence activation during receive, dispatch or an uncommitted receipt."""
        with self._lock:
            return any(not upload.cancelled and (
                upload.complete_path is None or upload.dispatch_pending
                or ((upload.cast_submitted or upload.storage_only) and not upload.receipt_saved))
                for upload in self._uploads.values())

    def pin_queue_paths(self, paths: list[str]) -> bool:
        """Pin existing upload files before queue publication; reject vanished files."""
        try:
            root = self.root.resolve()
            with self._lock:
                pending = set()
                for value in paths:
                    path = Path(value)
                    if (path.parent.resolve() != root or not _UPLOAD_STEM.fullmatch(path.stem)
                            or path.suffix.lower() not in VIDEO_SUFFIXES | AUDIO_SUFFIXES):
                        continue
                    resolved = path.resolve(strict=True)
                    if not stat.S_ISREG(resolved.lstat().st_mode):
                        return False
                    pending.add(resolved.stem)
                self._pending_queue_pins.update(pending)
            return True
        except (OSError, RuntimeError, ValueError):
            return False

    def confirm_queue_checkpoint(self) -> None:
        """Release provisional pins only after a durable queue checkpoint."""
        with self._lock:
            self._pending_queue_pins.clear()

    def _checkpoint_pins(self) -> frozenset[str] | None:
        """Protect queued upload identities, including completed partial aliases.

        None means the durable authority is unreadable: fail closed on disk
        reclamation until the next successful checkpoint read.
        """
        if self._checkpoint is None:
            return frozenset()
        held = queue_holds.held_items(self._checkpoint)
        if held is None:
            return None
        try:
            root = self.root.resolve()
            pinned = set()
            for item in held:
                media = Path(item).resolve()
                if (media.parent == root and _UPLOAD_STEM.fullmatch(media.stem)
                        and media.suffix.lower() in VIDEO_SUFFIXES | AUDIO_SUFFIXES | {".partial"}):
                    pinned.add(media.stem)
            return frozenset(pinned)
        except (OSError, RuntimeError, ValueError):
            return None

    def _active_playback_pin(self) -> frozenset[str] | None:
        """Return the lease of the upload artefact in playback (final name or a .partial alias)."""
        provider = self._active_playback_path
        if provider is None:
            return frozenset()
        try:
            value = provider()
        except Exception:  # noqa: BLE001 - unknown owner state must block reclamation
            return None
        if value is None:
            return frozenset()
        if not isinstance(value, (str, os.PathLike)):
            return None
        try:
            path = Path(value)
            if (path.parent.resolve() != self.root.resolve()
                    or not _UPLOAD_STEM.fullmatch(path.stem)):
                return frozenset()
        except (OSError, RuntimeError, TypeError, ValueError):
            return None
        return frozenset({path.stem})

    def _metadata_path(self, upload_id: str, *, storage_only: bool = False) -> Path:
        suffix = _STORAGE_META_SUFFIX if storage_only else _UPLOAD_META_SUFFIX
        return self.root / f"{upload_id}{suffix}"

    def _partial_path(self, upload_id: str, *, storage_only: bool = False) -> Path:
        suffix = _STORAGE_PARTIAL_SUFFIX if storage_only else ".partial"
        return self.root / f"{upload_id}{suffix}"

    def _sync_directory(self) -> None:
        if os.name == "nt":
            return
        fd = os.open(self.root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _remove_metadata(self, upload_id: str) -> None:
        paths_ = [self._metadata_path(upload_id),
                  self._metadata_path(upload_id, storage_only=True),
                  self.root / f".{upload_id}.upload.tmp"]
        try:
            for suffix in (_UPLOAD_META_SUFFIX, _STORAGE_META_SUFFIX):
                paths_.extend(self.root.glob(f".{upload_id}{suffix}-*.tmp"))
        except OSError:
            pass
        for path in paths_:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def _write_metadata(self, upload: _Upload) -> None:
        """Atomically checkpoint only the fsynced offset and its owner-bound recipe."""
        metadata = {
            "version": _STORAGE_META_VERSION if upload.storage_only else _UPLOAD_META_VERSION,
            "id": upload.upload_id,
            "owner": upload.owner,
            "name": upload.name,
            "suffix": upload.suffix,
            "size": upload.size,
            "committed": upload.committed,
            "created_at": upload.created_at,
            "last_at": upload.last_at,
            "queue_only": upload.queue_only,
            "audio_only": upload.audio_only,
            "batch_index": upload.batch_index,
            "batch_total": upload.batch_total,
        }
        if upload.guest_upload:
            metadata["guest_upload"] = True
        if upload.storage_only:
            metadata["expected_sha256"] = upload.expected_sha256
            if upload.media_catalogued and upload.directory_synced:
                metadata["stored"] = True
        elif upload.cast_submitted and upload.media_catalogued:
            metadata["accepted_queue"] = upload.dispatch_queue_only
        if upload.verified_stat is not None and upload.media_digest is not None:
            metadata["content"] = {"sha256": upload.media_digest,
                                   "stat": list(upload.verified_stat)}
        raw = json.dumps(metadata, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        store.replace_bytes(self._metadata_path(upload.upload_id, storage_only=upload.storage_only), raw)
        self._sync_directory()

    def _recover_uploads(self) -> None:
        """Recover uploads at their durable checkpoint without replaying playback intent."""
        try:
            for temp in (*self.root.glob(".*.upload.tmp"),
                         *self.root.glob(f".*{_UPLOAD_META_SUFFIX}-*.tmp"),
                         *self.root.glob(f".*{_STORAGE_META_SUFFIX}-*.tmp")):
                if temp.is_symlink() or temp.is_file():
                    temp.unlink(missing_ok=True)
            metadata_paths = tuple((path, suffix)
                                   for suffix in (_UPLOAD_META_SUFFIX, _STORAGE_META_SUFFIX)
                                   for path in self.root.glob(f"*{suffix}"))
        except OSError:
            return
        now = self._clock()
        for meta_path, meta_suffix in metadata_paths:
            upload_id = meta_path.name[:-len(meta_suffix)]
            storage_only = meta_suffix == _STORAGE_META_SUFFIX
            expected_version = _STORAGE_META_VERSION if storage_only else _UPLOAD_META_VERSION
            if not _UPLOAD_ID.fullmatch(upload_id):
                continue
            examined = None
            try:
                meta_info = meta_path.lstat()
                examined = sidecar_identity(meta_info)
                if (not stat.S_ISREG(meta_info.st_mode) or meta_path.is_symlink()
                        or meta_info.st_size > 4096):
                    raise ValueError("unsafe upload metadata")
                data = json.loads(meta_path.read_text(encoding="utf-8"))
                if (not isinstance(data, dict) or type(data.get("version")) is not int or data.get("version") != expected_version
                        or data.get("id") != upload_id
                        or not isinstance(data.get("owner"), str)
                        or not re.fullmatch(r"[0-9a-f]{64}", data["owner"])):
                    raise ValueError("invalid upload metadata identity")
                name, suffix, audio_only = _safe_name(data.get("name"), allow_other=storage_only)
                size, committed = data.get("size"), data.get("committed")
                created_at, last_at = data.get("created_at"), data.get("last_at")
                if (type(created_at) not in (int, float) or type(last_at) not in (int, float)
                        or not math.isfinite(created_at) or not math.isfinite(last_at)
                        or created_at > last_at or now - last_at > PARTIAL_TTL_SECONDS):
                    raise ValueError("expired or invalid upload metadata timestamps")
                # A host clock stepped backwards must not discard resumable bytes.
                last_at = min(last_at, now)
                created_at = min(created_at, last_at)
                if (type(size) is not int or not 0 < size <= MAX_UPLOAD_BYTES
                        or type(committed) is not int or not 0 <= committed <= size
                        or suffix != data.get("suffix")
                        or type(data.get("queue_only")) is not bool
                        or type(data.get("audio_only")) is not bool
                        or data.get("audio_only") != audio_only):
                    raise ValueError("invalid upload metadata fields")
                guest_upload = not storage_only and data.get("guest_upload") is True
                stored = data.get("stored", False)
                expected = data.get("expected_sha256")
                if (storage_only and (not isinstance(expected, str)
                                      or not re.fullmatch(r"[0-9a-f]{64}", expected))
                        or (not storage_only and expected is not None)):
                    raise ValueError("invalid upload checksum intent")
                if (type(stored) is not bool or (stored and not storage_only)
                        or (storage_only and ("accepted_queue" in data or not data["queue_only"]))
                        or (stored and committed != size)):
                    raise ValueError("invalid storage receipt")
                accepted = data.get("accepted_queue")
                if "accepted_queue" in data:
                    if type(accepted) is not bool or committed != size:
                        raise ValueError("invalid delivery receipt")
                partial = self._partial_path(upload_id, storage_only=storage_only)
                if accepted is not None or stored:
                    # A receipt records historical acceptance, not live playback.
                    # Keep its identity separate from resumable partial slots.
                    try:
                        record = self._media_catalogue().get(upload_id)
                    except (OSError, ValueError, sqlite3.Error):
                        continue
                    if (record is None or record.state != "published"
                            or (record.location_key, record.display_name, record.byte_length)
                            != (upload_id, name, size)
                            or (storage_only and record.digest != expected)):
                        continue
                    final = self.root / f"{upload_id}{suffix}"
                    if not final.exists():
                        final = partial  # completed progressive source on non-link filesystem
                    info = final.lstat()
                    if final.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_size != size:
                        continue
                    receipt = _Upload(
                        upload_id, data["owner"], name, suffix, size, partial,
                        created_at=float(created_at), last_at=float(last_at),
                        received=size, committed=size, queue_only=True if storage_only else accepted,
                        storage_only=storage_only, expected_sha256=expected, guest_upload=guest_upload,
                        audio_only=audio_only, recovered=True, complete_path=final,
                        directory_synced=True, media_validated=True, media_catalogued=True,
                        media_digest=record.digest, cast_submitted=not storage_only,
                        dispatch_queue_only=accepted, receipt_saved=True,
                        verified_stat=_cached_content_stat(data.get("content"), record.digest,
                                                           final))
                    with self._lock:
                        self._uploads[upload_id] = receipt
                    continue
                promoted = None
                recovered_digest = None
                try:
                    info = partial.lstat()
                except FileNotFoundError:
                    # Atomic rename may have succeeded just before power loss.
                    # An existing final file alone is not proof of completion.
                    if committed != size:
                        raise
                    candidate = self.root / f"{upload_id}{suffix}"
                    info = candidate.lstat()
                    if candidate.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_size != size:
                        raise ValueError("unsafe promoted upload") from None
                    try:
                        record = self._media_catalogue().get(upload_id)
                    except (OSError, ValueError, sqlite3.Error):
                        continue  # keep the sidecar for a later recovery attempt
                    if (record is None or record.state not in {"verified", "published"}
                            or (record.location_key, record.display_name, record.byte_length)
                            != (upload_id, name, size)):
                        continue  # preserve ambiguous bytes; do not authorize them
                    promoted, recovered_digest = candidate, record.digest
                else:
                    if partial.is_symlink() or not stat.S_ISREG(info.st_mode):
                        raise ValueError("unsafe partial upload")
                    if info.st_size < committed or info.st_size > size:
                        raise ValueError("partial does not contain its committed prefix")
                    if info.st_size != committed:
                        fd = os.open(partial, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | _O_BINARY)
                        try:
                            os.ftruncate(fd, committed)
                            os.fsync(fd)
                        finally:
                            os.close(fd)
                # A previous receiver command is not valid after a restart.
                # Preserve the media, but require a fresh explicit playback request.
                upload = _Upload(
                    upload_id, data["owner"], name, suffix, size, partial,
                    created_at=float(created_at), last_at=float(last_at), last_progress=float(last_at),
                    received=committed,
                    committed=committed, queue_only=True, audio_only=audio_only,
                    storage_only=storage_only, expected_sha256=expected, guest_upload=guest_upload,
                    recovered=True, complete_path=promoted,
                    recovered_final_digest=recovered_digest,
                    last_checkpoint=float(last_at),
                    batch_index=(data.get("batch_index") if type(data.get("batch_index")) is int else 0),
                    batch_total=(data.get("batch_total") if type(data.get("batch_total")) is int else 0),
                )
                with self._lock:
                    if sum(row.complete_path is None for row in self._uploads.values()) < MAX_ACTIVE_UPLOADS:
                        self._uploads[upload_id] = upload
            except FileNotFoundError:
                # A finalized or cancelled upload may have lost its partial
                # before its sidecar cleanup; it is not a resumable transfer.
                discard_examined_sidecar(meta_path, examined)
            except (OSError, UnicodeError, ValueError, TypeError, UploadError):
                # Torn or malformed metadata never authorizes an arbitrary path
                # or byte range. Leave its file for the TTL sweep.
                discard_examined_sidecar(meta_path, examined)

    def _verify_worker(self, scope: task_runtime.Scope) -> None:
        while True:
            with self._verify_lock:
                if self._closed or scope.cancelled or not self._verify_pending:
                    self._verify_pending.clear()
                    self._verify_thread = self._verify_scope = None
                    self._verify_lock.notify_all()
                    return
                upload_id = self._verify_pending[0]
            completed = False
            try:
                self._verify_stored(upload_id, scope)
                completed = True
            finally:
                with self._verify_lock:
                    if not completed:
                        # Runtime records the exception; future probes may retry.
                        self._verify_pending.clear()
                        self._verify_thread = self._verify_scope = None
                    elif self._verify_pending and self._verify_pending[0] == upload_id:
                        self._verify_pending.pop(0)
                    self._verify_lock.notify_all()

    def _verify_stored(self, upload_id: str, scope: task_runtime.Scope) -> None:
        """Hash one stored file off the request thread; record its stat identity."""
        with self._lock:
            upload = self._uploads.get(upload_id)
        if upload is None:
            return
        with upload.lock:
            path, expected = upload.complete_path, upload.media_digest
            if (upload.cancelled or path is None or expected is None
                    or upload.verified_stat is not None or upload.verify_failed):
                return
        try:
            before = _content_stat(path)
            digest, length = media_catalogue.MediaCatalogue.digest_file(path)
            after = _content_stat(path)
        except (OSError, ValueError):
            ok = False
        else:
            ok = before == after and (digest, length) == (expected, upload.size)
        with upload.lock:
            if (scope.cancelled or self._closed or upload.cancelled
                    or upload.complete_path != path or upload.media_digest != expected):
                return
            if not ok:
                upload.verify_failed = True
                return
            upload.verified_stat = after
            if upload.receipt_saved:
                try:
                    self._write_metadata(upload)
                except OSError:
                    pass  # The in-memory identity stays valid; persistence retries later.

    def _schedule_verify(self, upload_id: str) -> None:
        with self._verify_lock:
            if (self._closed or upload_id in self._verify_pending
                    or len(self._verify_pending) >= MAX_PENDING_VERIFICATIONS):
                return
            self._verify_pending.append(upload_id)
            if self._verify_thread is None:
                runtime = task_runtime.shared()
                scope = runtime.scope()
                self._verify_scope = scope
                self._verify_thread = runtime.spawn_daemon(
                    "upload-verify", scope, self._verify_worker,
                    thread_name="upload-verify", run_after_cancel=True)
                if self._verify_thread is None:
                    # Admission refused during shutdown: never strand a probe.
                    scope.cancel()
                    self._verify_scope = None
                    self._verify_pending.clear()
            self._verify_lock.notify_all()

    def wait_for_verification(self, timeout: float = 5.0) -> bool:
        """Test/diagnostic hook: wait until queued SHA-256 checks finish."""
        deadline = time.monotonic() + timeout
        with self._verify_lock:
            while self._verify_pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._verify_lock.wait(remaining)
        return True

    def find_existing(self, owner: str, name_value: object, size_value: object,
                      fingerprint: object) -> dict | None:
        """Return this owner's verified stored copy of a file, if it holds one.

        Quick check: name, size and the browser's v3 sampled fingerprint.
        The stored copy must still match the stat identity recorded when its
        full SHA-256 was verified; otherwise it is queued for a background
        re-check and this request uploads normally. Other owners' files are
        never considered, so a foreign file is indistinguishable from none.
        """
        if (not isinstance(owner, str) or not owner or not isinstance(fingerprint, str)
                or not _SAMPLE_FINGERPRINT.fullmatch(fingerprint)
                or type(size_value) is not int or not 0 < size_value <= MAX_UPLOAD_BYTES):
            return None
        try:
            name, _, _ = _safe_name(name_value)
        except UploadError:
            return None
        owner_key = hashlib.sha256(owner.encode("utf-8")).hexdigest()
        with self._lock:
            candidates = [row for row in self._uploads.values()
                          if row.size == size_value and row.name == name]
        for upload in candidates:
            if not hmac.compare_digest(upload.owner, owner_key):
                continue
            with upload.lock:
                if (upload.cancelled or upload.complete_path is None
                        or not upload.directory_synced or not upload.media_catalogued
                        or upload.media_digest is None or upload.recovered_final_digest is not None
                        or not upload.cast_submitted or upload.dispatch_pending
                        or upload.verify_failed):
                    continue
                path, verified = upload.complete_path, upload.verified_stat
                sample = upload.sample_fingerprint
            try:
                current = _content_stat(path)
            except (OSError, ValueError):
                continue
            if verified is None:
                self._schedule_verify(upload.upload_id)
                continue
            if current != verified:
                continue  # Modified since its SHA-256 was verified: never reuse.
            if sample is None:
                try:
                    sample = sampled_fingerprint(path, size_value)
                    if _content_stat(path) != verified:
                        continue
                except (OSError, ValueError):
                    continue
                with upload.lock:
                    upload.sample_fingerprint = sample
            if not hmac.compare_digest(sample, fingerprint):
                continue
            with self._lock:
                held = self._announced.get(owner_key)
                if held:
                    for index, row in enumerate(held[1]):
                        if row["name"] == name and row["size"] == size_value:
                            del held[1][index]
                            break
                    if not held[1]:
                        self._announced.pop(owner_key, None)
            return {"id": upload.upload_id, "name": upload.name, "path": path,
                    "audio_only": upload.audio_only}
        return None

    def find_existing_by_digest(self, owner: str, size: object, sha256: object, *,
                                storage_only: bool = False) -> dict | None:
        """Find an owned, durably published exact-byte copy, without room actions.

        The caller must compute the incoming file's full SHA-256, not a
        filename or sample. A receipt alone does not establish current bytes.
        Only the existing verified stat identity may authorise a hit; a
        missing identity schedules the existing bounded verification worker.
        """
        if (not isinstance(owner, str) or not owner or type(size) is not int
                or not 0 < size <= MAX_UPLOAD_BYTES or not isinstance(sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", sha256)):
            return None
        owner_key = hashlib.sha256(owner.encode("utf-8")).hexdigest()
        with self._lock:
            candidates = [row for row in self._uploads.values()
                          if row.size == size and row.complete_path is not None and row.receipt_saved
                          and hmac.compare_digest(row.owner, owner_key)
                          and (not storage_only or row.storage_only)]
        for upload in candidates:
            with upload.lock:
                if (upload.cancelled or upload.complete_path is None
                        or not upload.directory_synced or not upload.media_catalogued
                        or not upload.receipt_saved or upload.committed != upload.size
                        or upload.dispatch_pending or upload.verify_failed
                        or upload.recovered_final_digest is not None
                        or not upload.media_digest
                        or not hmac.compare_digest(upload.media_digest, sha256)):
                    continue
                path, verified = upload.complete_path, upload.verified_stat
                if verified is not None:
                    try:
                        if _content_stat(path) == verified:
                            return {"id": upload.upload_id, "name": upload.name,
                                    "path": path, "sha256": sha256, "size": size}
                    except (OSError, ValueError):
                        continue
            if verified is None:
                self._schedule_verify(upload.upload_id)
        return None

    def cast_lane_busy(self) -> bool:
        """Whether another upload holds the exclusive Play now lane (as in ``create``)."""
        with self._lock:
            return bool(self._cast_reservations(self._clock()))

    def _cast_reservations(self, now: float) -> list[_Upload]:
        return [row for row in self._uploads.values() if (
            not row.cancelled and not row.queue_only
            and not (row.cast_submitted and row.directory_synced)
            and (row.early_cast in {"requested", "active"}
                 or row.dispatch_pending
                 or now - row.last_at <= CAST_LANE_IDLE_SECONDS)
        )]

    def _remove_stale_completed(self, pinned: frozenset[str] = frozenset()) -> None:
        cutoff = self._clock() - COMPLETED_TTL_SECONDS
        try:
            paths = list(self.root.iterdir())
        except OSError:
            return
        for path in paths:
            if (path.suffix.lower() not in VIDEO_SUFFIXES | AUDIO_SUFFIXES
                    or not _UPLOAD_STEM.fullmatch(path.stem) or path.stem in pinned):
                continue
            upload = self._uploads.get(path.stem)
            if upload is not None and not upload.lock.acquire(blocking=False):
                continue
            try:
                if upload is not None and (upload.complete_path is None
                        or not upload.directory_synced or not upload.cast_submitted
                        or upload.dispatch_pending
                        or upload.early_cast in {"requested", "active"}):
                    continue
                info = path.lstat()
                if stat.S_ISREG(info.st_mode) and max(info.st_mtime, info.st_atime) < cutoff:
                    import guest_upload_tidy  # first use: keep it off the start-up import path
                    guest_upload_tidy.note_key(self.root, path)
                    path.unlink()
                    self._remove_metadata(path.stem)
            except OSError:
                continue
            finally:
                if upload is not None:
                    upload.lock.release()

    def _remove_expired_partials(self, pinned: frozenset[str] = frozenset()) -> None:
        cutoff = self._clock() - PARTIAL_TTL_SECONDS
        for path in (*self.root.glob("*.partial"), *self.root.glob(f"*{_STORAGE_PARTIAL_SUFFIX}")):
            if path.stem in pinned:
                continue
            upload = self._uploads.get(path.stem)
            if upload is not None and not upload.lock.acquire(blocking=False):
                continue
            try:
                if upload is not None and (upload.complete_path is None
                        or not upload.directory_synced or not upload.cast_submitted
                        or upload.dispatch_pending
                        or upload.early_cast in {"requested", "active"}
                        or (upload.keep_partial and
                            (self.root / f"{upload.upload_id}{upload.suffix}").exists())):
                    continue
                info = path.lstat()
                if path.is_file() and not path.is_symlink() and info.st_mtime < cutoff:
                    path.unlink()
                    self._remove_metadata(path.stem)
            except OSError:
                continue
            finally:
                if upload is not None:
                    upload.lock.release()

    def set_receiving(self, listener: Callable[[str, Path, str, int], None] | None) -> None:
        self._receiving = listener

    def _receiving_event(self, event: str, upload: "_Upload") -> None:
        if self._receiving is None or upload.queue_only or upload.storage_only or not upload.cast_target:
            return
        try:
            self._receiving(event, upload.partial_path, Path(upload.name).stem, upload.size)
        except (AttributeError, TypeError, ValueError):
            pass  # a queue-row hint must never fail an upload

    def _expire_uploads(self) -> None:
        # Called under the manager lock. An active chunk owns its upload lock.
        cutoff = self._clock() - PARTIAL_TTL_SECONDS
        for upload_id, upload in list(self._uploads.items()):
            if not upload.lock.acquire(blocking=False):
                continue
            try:
                if upload.cancelled:
                    # Rejected media has already been discarded. Do not let
                    # dead records consume one of the three active slots.
                    self._uploads.pop(upload_id, None)
                    continue
                if upload.receipt_saved and upload.last_at <= cutoff:
                    # Expire historical acknowledgement access, not media.
                    # Never unregister a live progressive reader here.
                    self._remove_metadata(upload_id)
                    self._uploads.pop(upload_id, None)
                    continue
                # A pending/active progressive cast still owns this path.
                # Reclaim it only after the receiver outcome is reconciled.
                if (upload.complete_path is None and upload.last_at <= cutoff
                        and upload.media_digest is None
                        and upload.early_cast not in {"requested", "active"}):
                    try:
                        upload.partial_path.unlink(missing_ok=True)
                    except OSError:
                        continue
                    self._remove_metadata(upload_id)
                    _cancel_progress(upload)
                    growing_http.unregister(upload.partial_path)
                    self._receiving_event("drop", upload)
                    self._uploads.pop(upload_id)
            finally:
                upload.lock.release()

    @update_admission.shared.wrap(_update_draining)
    def create(self, owner: str, name_value: object, size_value: object,
               client: str = "", *, queue_only: bool = False,
               cast_target: str | None = None, batch: tuple[int, int] | None = None,
               supersede_pending: bool = False, rtt_ms: object = None,
               throughput_bps: object = None, storage_only: bool = False,
               expected_sha256: str | None = None, mp4_boxes: object = None,
               guest_upload: bool = False) -> dict:
        if type(storage_only) is not bool or (storage_only and cast_target is not None):
            raise UploadError(400, "Invalid storage-only upload intent")
        if (storage_only and (not isinstance(expected_sha256, str)
                              or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256))
                or (not storage_only and expected_sha256 is not None)):
            raise UploadError(400, "Storage-only uploads require an exact SHA-256")
        name, suffix, audio_only = _safe_name(name_value, allow_other=storage_only)
        if type(size_value) is not int or not 0 < size_value <= MAX_UPLOAD_BYTES:
            raise UploadError(413, "The selected file size is invalid or too large")
        if audio_only and not storage_only and size_value > MAX_AUDIO_UPLOAD_BYTES:
            raise UploadError(413, "Audio uploads are limited to 512 MiB")
        if not isinstance(owner, str) or not owner:
            raise UploadError(401, "Sign in to upload a file")
        owner_key = hashlib.sha256(owner.encode("utf-8")).hexdigest()
        if storage_only:
            stored = self.find_existing_by_digest(owner, size_value, expected_sha256, storage_only=True)
            if stored is not None:
                return {**self.status(owner, stored["id"]), "reused": True}
        with self._lock:
            self._expire_uploads()
            if storage_only:
                for partial in self._uploads.values():
                    if (partial.storage_only and not partial.cancelled and not partial.verify_failed
                            and partial.complete_path is None and partial.received < partial.size
                            and partial.name == name and partial.size == size_value
                            and partial.expected_sha256 == expected_sha256
                            and hmac.compare_digest(partial.owner, owner_key)):
                        # The browser reads the live offset before sending any bytes.
                        # Avoid entering the upload lock while holding the manager lock.
                        return {"id": partial.upload_id, "room_transfer_id": _room_transfer_id(partial.upload_id),
                                "name": partial.name, "size": partial.size, "received": partial.committed,
                                "chunk_size": CHUNK_SIZE, "queue_only": True, "queue_reason": "",
                                "storage_only": True, "resumed": True}
            # Keep the receiver lane exclusive. A newly confirmed request may
            # replace only an older, as-yet unsubmitted same-target reservation.
            now = self._clock()
            reservations = self._cast_reservations(now)
            requested_queue = bool(storage_only or queue_only or audio_only)
            queue_only = bool(requested_queue or reservations)
            pending = [upload for upload in self._uploads.values()
                       if not upload.cancelled and upload.complete_path is None]
            if len(pending) >= MAX_ACTIVE_UPLOADS:
                raise UploadError(429, "Too many uploads are already in progress", code="room.rate_limited")
            reserved = sum(upload.size - upload.received for upload in pending)
            free = self._disk_usage(self.root).free
            if free - reserved - size_value < MIN_FREE_BYTES:
                raise UploadError(507, "Not enough free space to receive this file", code="upload.disk_full")
            for _ in range(4):
                upload_id = secrets.token_urlsafe(24)
                # Both namespaces share the final catalogue identity. Never reserve
                # an ID already represented in either one.
                if (upload_id in self._uploads or self._metadata_path(upload_id).exists()
                        or self._metadata_path(upload_id, storage_only=True).exists()
                        or self._partial_path(upload_id, storage_only=not storage_only).exists()
                        or (self.root / f"{upload_id}{suffix}").exists()):
                    continue
                partial = self._partial_path(upload_id, storage_only=storage_only)
                try:
                    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                 | getattr(os, "O_NOFOLLOW", 0) | _O_BINARY, 0o600)
                except FileExistsError:
                    continue
                os.close(fd)
                break
            else:
                raise UploadError(503, "Could not reserve a private upload file")
            # Nonblocking acquisition avoids inverting the upload/manager lock
            # order. Never interrupt an in-flight write or submitted decoder.
            previous = None
            if (supersede_pending and not requested_queue and cast_target
                    and len(reservations) == 1):
                candidate = reservations[0]
                if candidate.lock.acquire(blocking=False):
                    if (not candidate.cancelled and not candidate.queue_only
                            and candidate.cast_target == cast_target
                            and candidate.early_cast in {"idle", "declined"}
                            and not candidate.keep_partial and not candidate.dispatch_pending
                            and not candidate.cast_submitted and candidate.complete_path is None):
                        previous = candidate
                        queue_only = False
                    else:
                        candidate.lock.release()
            now = self._clock()
            upload = _Upload(upload_id, owner_key, name, suffix, size_value, partial,
                             client=str(client or "")[:64], created_at=now, last_at=now,
                             last_progress=now,
                             last_checkpoint=now,
                             queue_only=bool(queue_only or audio_only), storage_only=storage_only,
                             expected_sha256=expected_sha256,
                             guest_upload=not storage_only and guest_upload is True,
                             queue_reason="cast_lane_busy" if queue_only and not requested_queue else "",
                             audio_only=audio_only, cast_target=cast_target if not (queue_only or audio_only) else None,
                             index_plan=mp4_index.plan(mp4_boxes, size_value) if suffix in _INDEXED_SUFFIXES and mp4_boxes is not None else mp4_index.UNUSABLE)
            if batch and 1 <= batch[0] <= batch[1] <= 500:
                upload.batch_index, upload.batch_total = batch
            try:
                self._write_metadata(upload)
                self._uploads[upload_id] = upload
                if previous is not None:
                    # Recovery already restores all partials as queue-only.
                    # The next checkpoint will also persist this demotion.
                    previous.queue_only = True
                    previous.cast_target = None
                    previous.queue_reason = "superseded_cast"
            except OSError:
                self._remove_metadata(upload_id)
                try:
                    partial.unlink(missing_ok=True)
                except OSError:
                    pass
                raise UploadError(507, "The host could not save the upload checkpoint") from None
            finally:
                if previous is not None:
                    previous.lock.release()
            self._receiving_event("add", upload)
            held = self._announced.get(owner_key)
            if held:
                for index, row in enumerate(held[1]):
                    if row["name"] == name and row["size"] == size_value:
                        del held[1][index]
                        break
                if not held[1]:
                    self._announced.pop(owner_key, None)
                else:
                    self._announced[owner_key] = (now + ANNOUNCE_TTL_SECONDS, held[1])
        return {"id": upload_id, "room_transfer_id": _room_transfer_id(upload_id),
                "name": name, "size": size_value,
                "received": 0, "chunk_size": negotiate_chunk_size(rtt_ms, throughput_bps),
                "queue_only": upload.queue_only, "queue_reason": upload.queue_reason,
                **({"storage_only": True} if upload.storage_only else {})}

    def _get(self, owner: str, upload_id: str) -> _Upload:
        if not isinstance(upload_id, str) or not _UPLOAD_ID.fullmatch(upload_id):
            raise UploadError(404, "Upload not found. Choose the file again.", code="upload.not_found")
        with self._lock:
            upload = self._uploads.get(upload_id)
        owner_key = hashlib.sha256(owner.encode("utf-8")).hexdigest()
        if upload is None:
            raise UploadError(404, "Upload not found. Choose the file again.", code="upload.not_found")
        with upload.lock:
            if (upload.cancelled or not hmac.compare_digest(upload.owner, owner_key)
                    or (upload.receipt_saved
                        and self._clock() - upload.last_at >= PARTIAL_TTL_SECONDS)):
                raise UploadError(404, "Upload not found. Choose the file again.", code="upload.not_found")
        return upload

    def rebind_recovered_owner(self, previous_token: str, new_token: str) -> int:
        """Transfer durable resumable uploads after a fresh, successful room login.

        Possession of the browser's previous high-entropy HttpOnly token proves
        the persisted owner identity. Recovered queue-only uploads and historical
        accepted receipts are eligible; active casts and expired/cancelled
        records are never rebound.
        Each owner change is fsynced before it becomes visible in memory.
        """
        if (not isinstance(previous_token, str) or not _SESSION_OWNER_TOKEN.fullmatch(previous_token)
                or not isinstance(new_token, str) or not _SESSION_OWNER_TOKEN.fullmatch(new_token)
                or hmac.compare_digest(previous_token, new_token)):
            return 0
        previous_key = hashlib.sha256(previous_token.encode("utf-8")).hexdigest()
        new_key = hashlib.sha256(new_token.encode("utf-8")).hexdigest()
        now = self._clock()
        with self._lock:
            uploads = tuple(self._uploads.values())
        rebound = 0
        for upload in uploads:
            with upload.lock:
                if (upload.cancelled or not upload.recovered
                        or (not upload.queue_only and not upload.receipt_saved)
                        or (upload.complete_path is not None and upload.recovered_final_digest is None
                            and not upload.receipt_saved)
                        or upload.last_at > now or now - upload.last_at > PARTIAL_TTL_SECONDS
                        or not hmac.compare_digest(upload.owner, previous_key)):
                    continue
                old_owner = upload.owner
                upload.owner = new_key
                try:
                    self._write_metadata(upload)
                except OSError:
                    upload.owner = old_owner
                    continue
                upload.recovered = False
                rebound += 1
        return rebound

    def is_queue_only(self, owner: str, upload_id: str) -> bool:
        """Return the accepted action for a receipt, otherwise the reservation intent."""
        upload = self._get(owner, upload_id)
        return (upload.dispatch_queue_only is True if upload.cast_submitted
                else upload.queue_only)

    def cast_target(self, owner: str, upload_id: str) -> str | None:
        """Immutable server-side destination consent, including resumed uploads."""
        return self._get(owner, upload_id).cast_target

    def recovery_target(self, upload_id: str, path: str) -> str | None:
        """Internal retry consent; never expose this token to room status."""
        with self._lock:
            upload = self._uploads.get(upload_id)
            if (upload is None or upload.cancelled or upload.queue_only
                    or upload.dispatch_pending or upload.dispatch_queue_only is True
                    or not upload.directory_synced or not upload.media_catalogued
                    or upload.complete_path is None
                    or str(upload.complete_path) != path):
                return None
            return upload.cast_target

    def is_audio_only(self, owner: str, upload_id: str) -> bool:
        """Whether a validated source is audio-only and must never early-cast."""
        return self._get(owner, upload_id).audio_only

    def status(self, owner: str, upload_id: str) -> dict:
        upload = self._get(owner, upload_id)
        with upload.lock:
            if upload.cancelled:
                raise UploadError(404, "Upload not found. Choose the file again.", code="upload.not_found")
            return {"id": upload.upload_id, "room_transfer_id": _room_transfer_id(upload.upload_id),
                    "name": upload.name, "size": upload.size,
                    "received": upload.received, "committed": upload.committed,
                    "chunk_size": CHUNK_SIZE,
                    "complete": (upload.complete_path is not None and upload.directory_synced
                                 and upload.media_catalogued
                                 and (not upload.storage_only or upload.receipt_saved)),
                    "queue_only": (upload.dispatch_queue_only is True if upload.cast_submitted
                                   else upload.queue_only), "queue_reason": upload.queue_reason,
                    "ready_to_cast": upload.early_cast in {"requested", "active"},
                    "early_cast_state": upload.early_cast,
                    "early_cast_reason": (upload.early_cast_reason
                                          if upload.early_cast_reason in EARLY_CAST_REASONS else ""),
                    "receipt_saved": upload.receipt_saved,
                    "dispatch_state": ("stored" if upload.storage_only and upload.receipt_saved else
                                       "accepted" if upload.cast_submitted else
                                       "pending" if upload.dispatch_pending else "not_submitted"),
                    **({"storage_only": True} if upload.storage_only else {})}

    def _summary(self, upload: _Upload, now: float) -> dict:
        return upload_summary(upload, now)

    def by_id(self, upload_id: str) -> dict | None:
        """Display snapshot for one upload without an owner check (internal)."""
        with self._lock:
            upload = self._uploads.get(upload_id)
        if upload is None:
            return None
        return self._summary(upload, self._clock())

    def verified_storage_file(self, upload_id: str) -> tuple[Path, str, int]:
        """Resolve a committed storage-only file after rechecking its verified identity."""
        with self._lock:
            upload = self._uploads.get(upload_id)
        if upload is None:
            raise UploadError(404, "That shared file is no longer available.")
        with upload.lock:
            if (upload.cancelled or not upload.storage_only or not upload.receipt_saved
                    or not upload.media_catalogued or not upload.directory_synced
                    or upload.complete_path is None or upload.verified_stat is None
                    or upload.media_digest is None):
                raise UploadError(404, "That shared file is no longer available.")
            try:
                info = upload.complete_path.lstat()
                current = _content_stat(upload.complete_path)
            except OSError as exc:
                raise UploadError(404, "That shared file is no longer available.") from exc
            if (stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode)
                    or info.st_size != upload.size or current != upload.verified_stat):
                raise UploadError(409, "The shared source changed. Ask the sender to share it again.")
            return upload.complete_path, upload.name, upload.size

    def snapshot(self) -> list[dict]:
        """Every tracked upload, newest last, for the desktop activity display."""
        now = self._clock()
        with self._lock:
            uploads = list(self._uploads.values())
        return [self._summary(upload, now) for upload in uploads]

    def room_queue_receipts(self, queue_ids: set[str]) -> dict[str, dict]:
        with self._lock:
            return project_queue_receipts(self._uploads.values(), queue_ids)

    def room_transfers(self) -> list[dict]:
        now = self._clock()
        with self._lock:
            return project_room_transfers(self._uploads.values(), self._announced, now, PARTIAL_TTL_SECONDS)

    @update_admission.shared.wrap(_update_draining)
    def announce(self, owner: str, items: object) -> int:
        """Record a guest's not-yet-started batch files (names and sizes only)."""
        if not isinstance(owner, str) or not owner:
            raise UploadError(401, "Sign in to upload a file")
        key = hashlib.sha256(owner.encode("utf-8")).hexdigest()
        rows: list[dict] = []
        if isinstance(items, list):
            for item in items[:ANNOUNCE_MAX]:
                if not isinstance(item, dict):
                    continue
                size = item.get("size")
                if type(size) is not int or not 0 < size <= MAX_UPLOAD_BYTES:
                    continue
                try:
                    name, _suffix, audio = _safe_name(item.get("name"))
                except UploadError:
                    continue
                rows.append({"name": name, "size": size, "audio": audio,
                             "queue": bool(item.get("queue", True))})
        with self._lock:
            now = self._clock()
            for stale in [k for k, (expiry, _rows) in self._announced.items() if expiry <= now]:
                del self._announced[stale]
            self._announced.pop(key, None)
            if rows:
                self._announced[key] = (now + ANNOUNCE_TTL_SECONDS, rows)
                while len(self._announced) > ANNOUNCE_MAX_OWNERS:
                    del self._announced[next(iter(self._announced))]   # oldest announcement first
        return len(rows)

    def attach_index(self, owner: str, upload_id: str, index) -> bool:
        """Let far-ahead decoder reads of an early cast fetch from the uploader (#2303).

        *index* serves exact ranges on demand (``RangeSession``). Only an
        incomplete upload with a published early source accepts one.
        """
        upload = self._get(owner, upload_id)
        with upload.lock:
            source = upload.early_source
            if upload.cancelled or source is None or upload.received >= upload.size:
                return False
            source.index = index
            return True

    def mark_early_cast(self, upload_id: str, *, accepted: bool,
                        transient: bool = False) -> None:
        """Record whether the GUI accepted an early-cast request for an upload.

        ``transient`` (host busy or slow) re-arms the request after a short
        cooldown until the transfer finishes, without flooding the receiver.
        """
        with self._lock:
            upload = self._uploads.get(upload_id)
        if upload is None:
            return
        with upload.lock:
            if (not accepted and transient and upload.early_cast == "requested"
                    and upload.early_retries < EARLY_CAST_MAX_TRANSIENT_RETRIES):
                upload.early_retries += 1
                upload.early_retry_at = self._clock() + EARLY_CAST_RETRY_INTERVAL
                upload.early_cast = "idle"
            elif upload.early_cast == "requested":
                upload.early_cast = "active" if accepted else "declined"
                if not accepted:
                    upload.early_cast_reason = "receiver_declined"
            elif upload.early_cast == "active" and not accepted:
                upload.early_cast = "declined"
                upload.early_cast_reason = "receiver_declined"

    @update_admission.shared.wrap(_update_draining)
    def append(self, owner: str, upload_id: str, content_range: str,
               content_length: int, source: BinaryIO) -> dict:
        upload = self._get(owner, upload_id)
        match = _CONTENT_RANGE.fullmatch(content_range or "")
        if match is None:
            raise UploadError(400, "Use a valid byte range for this upload chunk")
        start, end, total = (int(part) for part in match.groups())
        chunk_length = end - start + 1
        if (total != upload.size or start < 0 or end >= total or end < start
                or chunk_length != content_length or chunk_length > CHUNK_SIZE):
            raise UploadError(400, "Upload chunk range or size is invalid")
        with upload.lock:
            if upload.cancelled:
                raise UploadError(404, "Upload not found. Choose the file again.", code="upload.not_found")
            if upload.complete_path is not None:
                raise UploadError(409, "This upload is already complete")
            if start != upload.received:
                raise UploadError(409, f"Upload expects byte offset {upload.received}")
            flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | _O_BINARY
            fd = os.open(upload.partial_path, flags)
            written = 0
            chunk_started = self._clock()
            rollback_safe = False
            previous_received = upload.received
            previous_committed = upload.committed
            previous_checkpoint = upload.last_checkpoint
            previous_last_at = upload.last_at
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_size < start:
                    raise UploadError(409, "The partial upload is unavailable; restart it")
                # A previous checkpoint may have been renamed before directory sync failed.
                # Republish the old durable offset before overwriting any retained bytes.
                if upload.checkpoint_uncertain:
                    self._write_metadata(upload)
                    upload.checkpoint_uncertain = False
                # Never extend a missing acknowledged prefix during rollback.
                rollback_safe = True
                if info.st_size != start:
                    os.ftruncate(fd, start)
                os.lseek(fd, start, os.SEEK_SET)
                while written < chunk_length:
                    limit = min(READ_SIZE, chunk_length - written)
                    block = source.read(limit)
                    if len(block) > limit:
                        raise UploadError(400, "Upload chunk exceeds its declared size")
                    if not block:
                        raise UploadError(400, "Upload chunk ended early; retry from the current offset")
                    view = memoryview(block)
                    while view:
                        amount = os.write(fd, view)
                        if amount <= 0:
                            raise OSError("short write while storing upload")
                        view = view[amount:]
                    written += len(block)
                received = start + written
                # Coalesced durable checkpoint: fsync when bounded bytes or
                # time have elapsed since the last durable offset.
                now = self._clock()
                if (received - upload.committed >= CHECKPOINT_BYTES
                        or now - upload.last_checkpoint >= CHECKPOINT_SECONDS):
                    os.fsync(fd)
                    upload.committed = received
                    upload.last_checkpoint = now
                    upload.last_at = now
                    upload.checkpoint_uncertain = True
                    self._write_metadata(upload)
                if upload.transfer_started_at is None:
                    upload.transfer_started_at = chunk_started
                    upload.transfer_started_offset = start
                with upload.progress_changed:
                    upload.received = received
                    upload.last_progress = self._clock()
                    upload.progress_changed.notify_all()
                upload.checkpoint_uncertain = False
            except BaseException:  # noqa: BLE001 - roll back the in-memory append then re-raise
                # The append is one in-memory transaction too: never report
                # bytes that rollback removed from the partial file.
                upload.received = previous_received
                upload.committed = previous_committed
                upload.last_checkpoint = previous_checkpoint
                upload.last_at = previous_last_at
                # Until metadata is known durable, preserve either possible checkpoint.
                if rollback_safe and not upload.checkpoint_uncertain:
                    try:
                        # External truncation must not turn lost bytes into zeros.
                        if os.fstat(fd).st_size >= start:
                            os.ftruncate(fd, start)
                            os.fsync(fd)
                    except OSError:
                        pass
                raise
            finally:
                os.close(fd)
            if upload.cancelled:
                raise UploadError(401, guest_messages.ACCESS_REMOVED_DURING_UPLOAD)
            upload.last_at = self._clock()
            ready = self._maybe_start_early_cast(upload)
            return {"id": upload.upload_id, "name": upload.name,
                    "size": upload.size, "received": upload.received,
                    "committed": upload.committed,
                    "complete": upload.received == upload.size,
                    "queue_only": upload.queue_only, "queue_reason": upload.queue_reason,
                    "ready_to_cast": ready,
                    "early_cast_state": upload.early_cast,
                    "early_cast_reason": (upload.early_cast_reason
                                          if upload.early_cast_reason in EARLY_CAST_REASONS else ""),
                    "tail_index": upload.tail_index,
                    "cast_path": str(upload.partial_path) if ready else None,
                    "client": upload.client}

    @staticmethod
    def _tail_index_admissible(upload: _Upload) -> bool:
        plan = upload.index_plan
        return (plan.needs_tail_fetch and upload.suffix in _INDEXED_SUFFIXES
                and _mp4_tail_index_layout(upload.partial_path) is not None)

    def _early_cast_buffer_ready(self, upload: _Upload) -> bool:
        if self._early_cast_min_bytes < early_cast_policy.FLOOR_BYTES:
            # Explicit small floors retain the byte-only test/tiny-media rule.
            ready = upload.received >= self._early_cast_min_bytes
            if not ready:
                upload.early_cast_reason = "below_floor"
            return ready
        started = upload.transfer_started_at
        elapsed = max(0.001, self._clock() - started) if started is not None else None
        rate = (upload.received - upload.transfer_started_offset) / elapsed if elapsed is not None else None
        decision = early_cast_policy.decide(upload.received, upload.size, rate,
                                           floor=self._early_cast_min_bytes)
        if not decision.start:
            upload.early_cast_reason = decision.reason
        return decision.start

    def _maybe_start_early_cast(self, upload: _Upload) -> bool:
        """Decide whether this upload can cast before it finishes arriving.

        Called with ``upload.lock`` held. Returns True on the single append that
        has enough buffered bytes and a complete progressive container index.
        """
        if upload.early_cast == "awaiting_index":
            return self._poll_awaiting_index(upload)
        if (upload.audio_only or upload.queue_only or upload.early_cast != "idle"
                or upload.received >= upload.size
                or self._clock() < upload.early_retry_at):
            return False
        if not self._early_cast_buffer_ready(upload):
            return False
        ready = (_mp4_index_state(upload.partial_path, upload.mp4_index_cursor)
                 if upload.suffix in _INDEXED_SUFFIXES
                 else is_progressively_castable(upload.name, upload.partial_path))
        if ready is None:
            # The durable prefix has not reached a complete index. Recheck
            # after the next acknowledged chunk rather than abandoning early cast.
            return False
        tail = (ready is False and self._tail_index_admissible(upload)
                and _mp4_tail_index_layout(upload.partial_path)[0] == upload.index_plan.mdat_offset)
        if not ready and not tail:
            upload.early_cast = "declined"
            if (upload.suffix in _INDEXED_SUFFIXES and not upload.index_plan.needs_tail_fetch
                    and _mp4_tail_index_layout(upload.partial_path) is not None):
                upload.early_cast_reason = "map_invalid"
            else:
                upload.early_cast_reason = "no_front_index"
            return False
        if not self._publish_early_source(upload):
            return False
        if tail:
            # The index is after the media data: hold dispatch until the uploader's
            # browser range channel is serving, else fall back to the full copy.
            upload.early_cast = "awaiting_index"
            upload.early_cast_reason = "awaiting_range_channel"
            upload.index_wait_started = self._clock()
            return False
        upload.early_cast = "requested"
        upload.early_cast_reason = "front_index_ready"
        upload.keep_partial = True
        return True

    def _publish_early_source(self, upload: _Upload) -> bool:
        # Preserve the reader generation across retries: the loopback URL may
        # already be open, even if receiver preparation returned a transient error.
        if upload.early_source is None:
            upload.early_source = growing_http.PartialFile(
                upload.partial_path, upload.size,
                lambda: (upload.received, upload.last_progress),
                lambda: upload.cancelled, changed=upload.progress_changed, clock=self._clock)
        if not growing_http.register(upload.partial_path, upload.early_source):
            # Saturation is transient. Continue accepting bytes and retry after
            # the normal cooldown; never expose the raw partial as a source.
            upload.early_retry_at = self._clock() + EARLY_CAST_RETRY_INTERVAL
            return False
        return True

    def _poll_awaiting_index(self, upload: _Upload) -> bool:
        """Dispatch once the uploader's range channel serves; give up to the full copy otherwise."""
        if upload.cancelled or upload.queue_only or upload.received >= upload.size:
            upload.early_cast = "declined"
            upload.early_cast_reason = "transfer_complete" if upload.received >= upload.size else "no_range_session"
            return False
        index = getattr(upload.early_source, "index", None)
        try:
            serving = index is not None and bool(index.is_serving())
        except Exception:  # noqa: BLE001 - a broken side channel only means: use the full copy
            serving = False
        if not serving:
            if self._clock() - upload.index_wait_started > EARLY_CAST_INDEX_WAIT:
                upload.early_cast = "declined"
                upload.early_cast_reason = "no_range_session"
            else:
                upload.early_cast_reason = "awaiting_range_channel"
            return False
        # The first admission preceded opening the index channel; a slower
        # transfer may no longer sustain playback. Re-evaluate at dispatch.
        if not self._early_cast_buffer_ready(upload):
            return False
        plan = upload.index_plan
        upload.early_source.index_bounds = (plan.moov_offset, plan.moov_offset + plan.moov_size)
        upload.tail_index = True
        upload.early_cast_reason = "tail_index_admitted"
        upload.early_cast = "requested"
        upload.keep_partial = True
        return True

    @update_admission.shared.wrap(_update_draining)
    def finalize(self, owner: str, upload_id: str, *,
                 queue_only: bool | None = None, storage_only: bool = False) -> tuple[Path, str, bool]:
        upload = self._get(owner, upload_id)
        with upload.lock:
            if upload.cancelled:
                raise UploadError(404, "Upload not found. Choose the file again.", code="upload.not_found")
            if type(storage_only) is not bool or storage_only != upload.storage_only:
                raise UploadError(409, "Upload delivery intent does not match its reservation")
            # Storage-only copies include arbitrary documents. They must never
            # enter the playback validation path, even though their recovery
            # record reserves the upload as non-queueable.
            intent = not upload.storage_only and (upload.queue_only or bool(queue_only))
            if intent and upload.early_cast in {"requested", "active"}:
                # A progressive cast owns this source. Queue validation can
                # discard unreadable media, so never change the action here.
                raise UploadError(409, "Casting has already been requested for this upload")
            if upload.dispatch_pending or upload.early_cast == "requested":
                raise UploadError(409, "The host is still processing this upload. Retry shortly.")
            if upload.cast_submitted and upload.dispatch_queue_only != intent:
                raise UploadError(409, "This upload already has a different accepted room action.")
            if upload.complete_path is None and upload.received != upload.size:
                raise UploadError(409, f"Upload is incomplete at byte {upload.received}")
            if upload.recovered_final_digest is not None:
                # Hash only when the authenticated owner retries finalisation,
                # not on startup or on the control/status publication path.
                try:
                    if upload.complete_path is None or upload.complete_path.is_symlink():
                        raise ValueError("unsafe promoted source")
                    digest, length = media_catalogue.MediaCatalogue.digest_file(upload.complete_path)
                except (OSError, ValueError) as exc:
                    raise UploadError(409, "Recovered upload could not be verified") from exc
                if ((digest, length) != (upload.recovered_final_digest, upload.size)
                        or (upload.storage_only and digest != upload.expected_sha256)):
                    raise UploadError(409, "Recovered upload checksum does not match")
                upload.media_digest = digest
                upload.recovered_final_digest = None
                try:
                    upload.verified_stat = _content_stat(upload.complete_path)
                except (OSError, ValueError):
                    upload.verified_stat = None
            if upload.complete_path is None:
                # Ensure all received bytes are durable before completion.
                if upload.received > upload.committed:
                    fd = os.open(upload.partial_path,
                                 os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | _O_BINARY)
                    previous_committed = upload.committed
                    previous_checkpoint = upload.last_checkpoint
                    try:
                        os.fsync(fd)
                        upload.committed = upload.received
                        upload.last_checkpoint = self._clock()
                        self._write_metadata(upload)
                    except BaseException:  # noqa: BLE001 - restore checkpoint then re-raise
                        # Bytes remain available for retry. Even an ambiguous
                        # sidecar rename must not let this process skip the next sync.
                        upload.committed = previous_committed
                        upload.last_checkpoint = previous_checkpoint
                        raise
                    finally:
                        os.close(fd)
                flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | _O_BINARY
                fd = os.open(upload.partial_path, flags)
                try:
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_size != upload.size:
                        raise UploadError(409, "The completed upload size did not match")
                finally:
                    os.close(fd)
                if upload.media_digest is None:
                    try:
                        self._media_catalogue()  # Fail before hashing a large payload.
                    except (OSError, ValueError, sqlite3.Error) as exc:
                        raise UploadError(507, "The host could not open the media catalogue") from exc
                    try:
                        digest, length = media_catalogue.MediaCatalogue.digest_file(
                            upload.partial_path)
                    except (OSError, ValueError) as exc:
                        raise UploadError(409, "The completed upload could not be verified") from exc
                    if length != upload.size:
                        raise UploadError(409, "The completed upload size did not match")
                    if upload.storage_only and digest != upload.expected_sha256:
                        raise UploadError(409, "Uploaded bytes do not match the reserved SHA-256")
                    upload.media_digest = digest
                    try:
                        upload.verified_stat = _content_stat(upload.partial_path)
                    except (OSError, ValueError):
                        upload.verified_stat = None
                if upload.storage_only and upload.media_digest != upload.expected_sha256:
                    raise UploadError(409, "Uploaded bytes do not match the reserved SHA-256")
                self._persist_media_record(upload, "verified")
                if upload.keep_partial:
                    # A progressive cast may still be reading this exact path
                    # (and Windows refuses to rename an open file), so keep it
                    # stable instead of moving it to the final name.
                    # Publish a durable final-name alias without moving the
                    # live source or duplicating its bytes. Recovery can then
                    # distinguish finished media from interrupted partials.
                    destination = self.root / f"{upload.upload_id}{upload.suffix}"
                    try:
                        os.link(upload.partial_path, destination)
                    except FileExistsError:
                        if destination.is_symlink() or not destination.samefile(upload.partial_path):
                            raise UploadError(409, "Completed upload name is already occupied") from None
                    except OSError as exc:
                        if exc.errno not in _NO_HARDLINK_ERRNOS:
                            raise
                        # No hard links here: finish without the alias; the
                        # verified catalogue record still marks it complete.
                    upload.complete_path = upload.partial_path
                    # The new directory entry must be synced before success.
                else:
                    destination = self.root / f"{upload.upload_id}{upload.suffix}"
                    # Directory fsync follows below; a failed rename keeps the partial.
                    store.promote_file(upload.partial_path, destination,
                                       durable=False, keep_source=True)
                    upload.complete_path = destination
            if not upload.directory_synced:
                # Persist the rename before acknowledging finalisation. If a
                # directory sync fails, retry this step at the existing path.
                try:
                    dir_fd = os.open(self.root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                    try:
                        os.fsync(dir_fd)
                    finally:
                        os.close(dir_fd)
                except OSError:
                    if os.name != "nt":
                        raise
                upload.directory_synced = True
            if intent and not upload.media_validated:
                import media_probe_runner
                try:
                    import streamer
                    media = media_probe_runner.in_background(streamer.ffprobe, upload.complete_path)
                except media_probe_runner.ProbeBusy as exc:
                    raise UploadError(503, media_probe_runner.BUSY) from exc  # the file is kept for the retry
                except Exception as exc:  # noqa: BLE001 - an unprobeable upload is discarded
                    if upload.complete_path != upload.partial_path:
                        upload.complete_path.unlink(missing_ok=True)
                    elif upload.keep_partial:
                        (self.root / f"{upload.upload_id}{upload.suffix}").unlink(missing_ok=True)
                    upload.complete_path = None
                    _cancel_progress(upload)
                    growing_http.unregister(upload.partial_path)
                    upload.partial_path.unlink(missing_ok=True)
                    self._remove_metadata(upload_id)
                    message = ("The uploaded file is not readable audio" if upload.audio_only
                               else "The uploaded file is not readable media")
                    raise UploadError(422, message) from exc
                duration_valid = math.isfinite(media.duration) and media.duration > 0
                playable = bool(media.audio_streams or media.has_video)
                audio_valid = (not upload.audio_only or (
                    media.is_audio_only and bool(media.audio_streams)
                    and duration_valid and media.duration <= MAX_AUDIO_DURATION_SECONDS
                ))
                if not playable or not duration_valid or not audio_valid:
                    if upload.complete_path != upload.partial_path:
                        upload.complete_path.unlink(missing_ok=True)
                    elif upload.keep_partial:
                        (self.root / f"{upload.upload_id}{upload.suffix}").unlink(missing_ok=True)
                    upload.complete_path = None
                    _cancel_progress(upload)
                    growing_http.unregister(upload.partial_path)
                    upload.partial_path.unlink(missing_ok=True)
                    self._remove_metadata(upload_id)
                    message = (
                        "Choose a readable audio file up to 24 hours long"
                        if upload.audio_only else
                        "Choose a readable audio or video file with a playable track"
                    )
                    raise UploadError(422, message)
                upload.media_validated = True
            if upload.storage_only:
                # A historical receipt is not proof that the current bytes still match.
                try:
                    current = _content_stat(upload.complete_path)
                    if current != upload.verified_stat:
                        digest, length = media_catalogue.MediaCatalogue.digest_file(upload.complete_path)
                        if ((digest, length) != (upload.expected_sha256, upload.size)
                                or _content_stat(upload.complete_path) != current):
                            raise UploadError(409, "Stored bytes no longer match the reserved SHA-256")
                        upload.verified_stat = current
                    if upload.media_digest != upload.expected_sha256:
                        raise UploadError(409, "Stored bytes do not match the reserved SHA-256")
                except (OSError, ValueError) as exc:
                    if isinstance(exc, UploadError):
                        raise
                    raise UploadError(409, "Stored bytes could not be verified") from exc
            if not upload.media_catalogued:
                self._persist_media_record(upload, "published")
                upload.media_catalogued = True
            if upload.storage_only:
                if not upload.receipt_saved:
                    self._save_receipt(upload)
                return upload.complete_path, upload.name, False
            # Keep the owner-bound checkpoint until acceptance is persisted.
            # A failed receipt write must retry the write, never the room action.
            if upload.cast_submitted and not upload.receipt_saved:
                self._save_receipt(upload)
            should_dispatch = not upload.cast_submitted
            if should_dispatch:
                upload.dispatch_pending = True
                upload.dispatch_queue_only = intent
            return upload.complete_path, upload.name, should_dispatch

    def _save_receipt(self, upload: _Upload) -> None:
        if not upload.media_catalogued or not upload.directory_synced:
            raise UploadError(409, "Media storage is not committed")
        try:
            upload.last_at = self._clock()
            self._write_metadata(upload)
        except OSError as exc:
            raise UploadError(507, "Media saved; delivery receipt could not be saved. Retry shortly.") from exc
        if upload.cancelled:
            self._remove_metadata(upload.upload_id)
            raise UploadError(404, "Upload access was removed", code="upload.not_found")
        upload.receipt_saved = True
        if upload.guest_upload:
            import guest_upload_tidy
            guest_upload_tidy.mark(self.root, upload)

    def finish_dispatch(self, owner: str, upload_id: str, *, accepted: bool) -> None:
        upload = self._get(owner, upload_id)
        with upload.lock:
            if upload.cancelled:
                raise UploadError(404, "Upload not found. Choose the file again.", code="upload.not_found")
            if upload.storage_only:
                raise UploadError(409, "Storage-only uploads cannot dispatch a room action")
            if upload.dispatch_pending:
                upload.dispatch_pending = False
                upload.cast_submitted = accepted
                if not accepted:
                    upload.dispatch_queue_only = None
            if accepted and upload.cast_submitted and not upload.receipt_saved:
                self._save_receipt(upload)

    def remove_room_media(self, upload_id: str, name: str, *,
                          before_remove: Callable[[], None] | None = None,
                          verified_stat: tuple[int, int, int] | None = None) -> None:
        """Remove only room-owned, idle published bytes by server-resolved identity."""
        if not isinstance(upload_id, str) or not _UPLOAD_ID.fullmatch(upload_id):
            raise UploadError(404, "That file is not a managed room upload.")
        _, suffix, _ = _safe_name(name, allow_other=True)
        with self._lock:
            upload = self._uploads.get(upload_id)
            if upload is not None and not upload.lock.acquire(blocking=False):
                raise UploadError(409, "This transfer is still in use. Try again later.")
            try:
                if upload is not None and (
                        not upload.receipt_saved or upload.dispatch_pending
                        or upload.early_cast in {"requested", "active"}):
                    raise UploadError(409, "This transfer is still in use. Try again later.")
                pinned, active = self._checkpoint_pins(), self._active_playback_pin()
                if pinned is None:
                    raise UploadError(409, "SmoothCast can't read the saved Up Next list, so it kept this file. "
                                           "Restart SmoothCast, then try again.")
                if (active is None
                        or upload_id in pinned | active | self._pending_queue_pins):
                    raise UploadError(409, "Remove the file from Up Next and stop playback before deleting it.")
                self._remove_idle_media(upload_id, name, suffix, upload, before_remove, verified_stat)
            finally:
                if upload is not None:
                    upload.lock.release()

    def _remove_idle_media(self, upload_id: str, name: str, suffix: str,
                           upload: _Upload | None,
                           before_remove: Callable[[], None] | None = None,
                           verified_stat: tuple[int, int, int] | None = None) -> None:
        # Caller holds both applicable locks; no new queue pin or upload write can race deletion.
        final = self.root / f"{upload_id}{suffix}"
        # A completed early-cast upload keeps its live source at the partial name
        # with a final-name hard link; reclaim it once growing_http releases its lease (#5470).
        partials = [self._partial_path(upload_id), self._partial_path(upload_id, storage_only=True)]
        metadata = [self._metadata_path(upload_id), self._metadata_path(upload_id, storage_only=True)]
        try:
            if any(growing_http.is_arriving(path) for path in partials):
                raise UploadError(409, "A progressive source is still being read.")
            catalogue = self._media_catalogue()
            record = catalogue.get(upload_id)
            if record is None:
                present = [path for path in [final, *metadata, *partials]
                           if path.exists() or path.is_symlink()]
                if present:
                    try:
                        verified_peer = (upload is None and verified_stat is not None
                                         and _content_stat(final) == verified_stat)
                    except (OSError, ValueError):
                        verified_peer = False
                    if not verified_peer:
                        raise UploadError(
                            409, "This file has no verified storage record; deletion is not safe.")
                    if before_remove is not None:
                        before_remove()
                    for path in metadata:
                        path.unlink(missing_ok=True)
                    self._sync_directory()
                    for path in [final, *partials]:
                        path.unlink(missing_ok=True)
                    self._sync_directory()
                    return
                if before_remove is not None:
                    before_remove()
                return  # Missing historical share: only the ledger row needs removal.
            if (record.location_key != upload_id or record.display_name != name
                    or record.state not in {"published", "unavailable"}):
                raise UploadError(409, "The stored file is not confirmed safe to remove.")
            if before_remove is not None:
                before_remove()
            # Remove recovery handles before unpublishing; a crash cannot recover
            # a stale receipt or partial and republish previously removed bytes.
            for path in metadata:
                path.unlink(missing_ok=True)
            self._sync_directory()
            catalogue.put(media_catalogue.MediaRecord(
                record.media_id, record.digest, record.byte_length, record.display_name,
                "unavailable", record.location_key))
            if upload is not None:
                _cancel_progress(upload)
                self._uploads.pop(upload_id, None)
            for path in [final, *partials]:
                path.unlink(missing_ok=True)
            self._sync_directory()
        except UploadError:
            raise
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise UploadError(507, "Could not finish removing the stored file. Retry shortly.") from exc

    def cancel(self, owner: str, upload_id: str) -> None:
        upload = self._get(owner, upload_id)
        with upload.lock:
            if upload.cancelled:
                raise UploadError(404, "Upload not found. Choose the file again.", code="upload.not_found")
            if upload.storage_only and upload.media_catalogued:
                raise UploadError(409, "Storage is already committed; use media management to remove it")
            if (upload.cast_submitted or upload.dispatch_pending
                    or upload.early_cast in {"requested", "active"}):
                raise UploadError(409, "Casting has already been requested for this upload")
            try:
                (upload.complete_path or upload.partial_path).unlink()
            except FileNotFoundError:
                pass
            self._remove_metadata(upload_id)
            _cancel_progress(upload)
            growing_http.unregister(upload.partial_path)
            self._receiving_event("drop", upload)
            with self._lock:
                self._uploads.pop(upload_id, None)

    def revoke_owner_keys(self, owner_keys: set[str]) -> int:
        """Cancel a revoked guest's uploads without touching media in playback.

        Owner keys are SHA-256 cookie digests already held by the portal, never
        raw session secrets. In-flight writes may hold their per-upload lock;
        mark them cancelled immediately and leave that partial for the normal
        crash/expiry sweep rather than deleting a file still being written.
        """
        with self._lock:
            for key in owner_keys:
                self._announced.pop(key, None)
            targets = []
            for upload_id, upload in list(self._uploads.items()):
                if upload.owner in owner_keys:
                    _cancel_progress(upload)
                    self._receiving_event("drop", upload)
                    targets.append(upload)
                    self._uploads.pop(upload_id, None)
        for upload in targets:
            if upload.cast_submitted or upload.media_catalogued:
                # Revoke the delivery handle, not already published media.
                # A concurrent receipt writer also checks cancellation after save.
                self._remove_metadata(upload.upload_id)
                continue
            if upload.dispatch_pending or upload.keep_partial:
                continue  # May be in use by a locally owned receiver session.
            if not upload.lock.acquire(blocking=False):
                continue
            try:
                try:
                    (upload.complete_path or upload.partial_path).unlink(missing_ok=True)
                except OSError:
                    pass  # Do not break room revocation over disk cleanup.
                self._remove_metadata(upload.upload_id)
            finally:
                upload.lock.release()
        return len(targets)

    def close(self) -> None:
        """Detach live transfers without deleting their crash-safe checkpoints.

        A graceful version bounce is not a user cancellation. Keep the partial
        and last durable owner-bound sidecar exactly as written by append.
        Recovery will truncate any volatile suffix; don't introduce a new
        blocking fsync or rewrite a checkpoint during shutdown. Wake progressive
        readers, but never replay their receiver command on the next start.
        """
        with self._verify_lock:
            self._closed = True
            if self._verify_scope is not None:
                self._verify_scope.cancel()
            self._verify_pending.clear()
            self._verify_lock.notify_all()
        with self._lock:
            uploads = list(self._uploads.values())
            self._uploads.clear()
        for upload in uploads:
            with upload.lock:
                _cancel_progress(upload)
