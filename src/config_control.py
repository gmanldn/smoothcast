"""Pure, bounded validation of untrusted JSON preferences before GTK uses them.

Never mutate caller defaults or retain their nested list/dict identities.
One malformed value must not discard other valid settings.
"""
from __future__ import annotations

from collections import deque
from copy import deepcopy
from contextlib import contextmanager
import errno
import json
import math
import os
from pathlib import Path
import shutil
import stat
import threading
import time
from collections.abc import Callable, Iterator
import aspect_override
import parametric_eq
import picture_adjustments
import store
import task_runtime

import audio_delay
import bookmarks
import cache_policy
import config_read
import subtitle_delay
import subtitle_search
import accent
import density
import subtitle_style
import language_prefs
import library_folders
from portal_room import clean_room_name
import loudness
import watch_history


_OPTIONS = {
    "quality": frozenset({"high", "balanced", "saver"}),
    "picture_enhancement": frozenset(picture_adjustments.ENHANCEMENT_PRESETS),
    "audio": frozenset({"original", "dialogue", "night"}),
    "audio_loudness": frozenset(loudness.TARGETS),
    "subs": frozenset({"off", "auto", "pick", "embedded"}),
    "color_scheme": frozenset({"default", "force-light", "prefer-dark"}),
    "subtitle_style": frozenset(subtitle_style.PRESETS),
    "accent": accent.IDS,
    "density": density.IDS,
    "update_channel": frozenset({"develop", "main"}),
}
_LIMITED_MAPS = frozenset({
    "positions", "audio_track_by_file", "subtitle_track_by_file",
    "device_last_used", "subtitle_delay_by_file", "audio_delay_by_file",
    "picture_by_file",
})
_MAX_PATH = 4096
_MAX_ITEMS = 512


def _number(value: object) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, TypeError):
        return False


def sanitise_config(raw: object, defaults: dict) -> dict:
    """Return an independent validated settings map.

    Corrupt/unknown individual keys revert to defaults, not the whole file.
    Small bounded collections prevent hostile JSON from blocking the GTK
    thread when the user launches the application.
    """
    cfg = deepcopy(defaults)
    if not isinstance(raw, dict):
        return cfg
    # Existing installations had an explicit quality choice but no auto-mode
    # flag. Preserve that user's preference; only fresh profiles default auto.
    if ("quality_auto" in defaults and "quality" in raw
            and "quality_auto" not in raw):
        cfg["quality_auto"] = False
    # Legacy profiles wrote these switches as false by default. Adopt the new
    # standard once, then retain deliberate administrator overrides on later saves.
    legacy_acquisition = ("acquisition_defaults_applied" in defaults
                          and raw.get("acquisition_defaults_applied") is not True)
    for key, value in raw.items():
        if legacy_acquisition and key in {"acquisition_defaults_applied",
                                          "portal_link_youtube", "portal_link_magnet",
                                          "mesh_remote_acquisition", "mesh_accept_acquisition"}:
            continue
        if key not in defaults:
            continue
        baseline = defaults[key]
        if key in _OPTIONS:
            if isinstance(value, str) and value in _OPTIONS[key]:
                cfg[key] = value
        elif key in picture_adjustments.DEFAULTS:
            cfg[key] = picture_adjustments.validated(key, value)
        elif key == "room_name":
            cfg[key] = clean_room_name(value)
        elif key == "watch_history":
            cfg[key] = watch_history.clean(value)
        elif key == "bookmarks":
            cfg[key] = bookmarks.clean(value)
        elif key == "library_folders":
            cfg[key] = library_folders.to_config(library_folders.load({key: value}))
        elif key == "subtitle_search_folders":
            cfg[key] = subtitle_search.clean_folders(value)
        elif key in {"recents", "favourites", "cast_targets", "device_favourites"}:
            if isinstance(value, list):
                limit = 8 if key == "recents" else (
                    16 if key in {"favourites", "device_favourites"} else 32)
                cfg[key] = [
                    item for item in value[:_MAX_ITEMS]
                    if isinstance(item, str) and 0 < len(item) <= _MAX_PATH
                ][:limit]
        elif key in {"preferred_audio_languages", "preferred_subtitle_languages"}:
            cfg[key] = language_prefs.clean_languages(value)
        elif key == "eq_bands":
            try:
                cfg[key] = parametric_eq.parse_bands(value) if value else []
            except ValueError:
                pass  # a damaged curve reverts to none; the preset still applies
        elif key == "language_overrides":
            cfg[key] = language_prefs.clean_overrides(value)
        elif key in _LIMITED_MAPS:
            if isinstance(value, dict):
                clean: dict = {}
                for path, selection in deque(value.items(), maxlen=_MAX_ITEMS):  # newest kept (#5979)
                    if not isinstance(path, str) or not 0 < len(path) <= _MAX_PATH:
                        continue
                    if key in {"positions", "device_last_used"}:
                        if _number(selection) and 0 <= selection <= 1e12:
                            clean[path] = float(selection)
                    elif key == "subtitle_delay_by_file":
                        if (type(selection) is int and selection != 0
                                and -subtitle_delay.LIMIT_MS <= selection <= subtitle_delay.LIMIT_MS):
                            clean[path] = selection
                    elif key == "audio_delay_by_file":
                        if (type(selection) is int and selection != 0
                                and -audio_delay.LIMIT_MS <= selection <= audio_delay.LIMIT_MS):
                            clean[path] = selection
                    elif key == "picture_by_file":
                        if isinstance(selection, dict):
                            preset = {
                                name: picture_adjustments.validated(name, item)
                                for name, item in selection.items()
                                if name in picture_adjustments.DEFAULTS
                            }
                            enhancement = picture_adjustments._preset(
                                selection.get(picture_adjustments.ENHANCEMENT_KEY))
                            if enhancement is not None:
                                preset[picture_adjustments.ENHANCEMENT_KEY] = enhancement
                            if preset:
                                clean[path] = preset
                    elif type(selection) is int and -1 <= selection <= 1024:
                        clean[path] = selection
                cfg[key] = clean
        elif type(baseline) is bool:
            if type(value) is bool:
                cfg[key] = value
        elif key == "rotation":
            if type(value) is int and value in (0, 90, 180, 270):
                cfg[key] = value
        elif key == "aspect_override":
            if isinstance(value, str) and value in aspect_override.MODES:
                cfg[key] = value
        elif type(baseline) is int:
            lo, hi = (-100000, 100000) if key in {"window_x", "window_y"} else (
                (0, 1440) if key == "sleep_timer_minutes" else (
                (0, 600) if key == "sleep_fade_seconds" else (
                    (0, cache_policy.MAX_CAP_MB) if key == "cache_cap_mb" else (
                    (0, cache_policy.MAX_MESH_CACHE_GB) if key == "mesh_cache_gb" else (
                        (1024, 65535) if key == "hls_port" else (
                            (0, 65535) if key == "portal_port" else (1, 10000)
                        )))))
            )
            if type(value) is int and lo <= value <= hi:
                if key != "portal_port" or value == 0 or 49152 <= value <= 65535:
                    cfg[key] = value
        elif type(baseline) is float:
            bounds = {
                "audio_gain": (0, 24),
                "ducking_db": (-24, 0),
                "playback_speed": (0.5, 2),
                "subtitle_boost_db": (0, 12),
                "audio_sync_ms": (-5000, 5000),
                "sleep_timer_deadline": (0, 1e12),
            }
            lo, hi = bounds.get(key, (-1e12, 1e12))
            if _number(value) and lo <= value <= hi:
                cfg[key] = float(value)
        elif isinstance(baseline, str):
            if isinstance(value, str) and len(value) <= _MAX_PATH and (
                key != "device" or value.strip()
            ):
                cfg[key] = value
    return cfg


# --- Schema versioning and migration (issue #273) ---------------------------
#
# ``schema_version`` is the integer format of config.json. A file without it is
# version 0 (every release before versioning); its keys already match version
# 1, so that migration only stamps the version. To change the format: bump
# SCHEMA_VERSION, add MIGRATIONS[old] returning the new-shape dict, test it.
SCHEMA_VERSION = 1


class ConfigSchemaError(ValueError):
    """The saved settings use a schema this release cannot safely handle."""


def _v0_to_v1(raw: dict) -> dict:
    return raw


MIGRATIONS = {0: _v0_to_v1}
# Paths whose original file must not be overwritten (newer schema, failed
# migration, unreadable). Saves to them are skipped for this process.
_PROTECTED: set[str] = set()
_CORRUPT_BACKED_UP: set[str] = set()
_STATE_LOCK = threading.RLock()
_BASELINES: dict[str, dict] = {}
_FILE_LOCKS: dict[str, threading.RLock] = {}
_MISSING = object()


def _path_key(path: Path) -> str:
    return str(path.resolve())


def _remember(path: Path, cfg: dict) -> dict:
    with _STATE_LOCK:
        _BASELINES[_path_key(path)] = deepcopy(cfg)
    return cfg


@contextmanager
def _advisory_lock(path: Path) -> Iterator[None]:
    """Serialize writers across threads and processes on all supported OSes."""
    key = _path_key(path)
    with _STATE_LOCK:
        thread_lock = _FILE_LOCKS.setdefault(key, threading.RLock())
    with thread_lock:
        lock_path = path.with_name(path.name + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+b") as lock_file:
            if os.name == "nt":
                import msvcrt

                deadline = time.monotonic() + 30
                while True:
                    # No data is ever read or written in the lock file, so lock byte 0 even
                    # while the file is empty (Windows allows locking past EOF). Writing a
                    # seed byte raced: two first-time writers both appended, and the loser's
                    # write landed on the byte the winner had locked, a mandatory-lock
                    # PermissionError that save_file reported as a refused save (#2142).
                    lock_file.seek(0)
                    try:
                        msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError as exc:
                        if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                            raise
                        if time.monotonic() >= deadline:
                            raise TimeoutError("timed out locking SmoothCast settings") from exc
                        time.sleep(0.01)
                try:
                    yield
                finally:
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


#: Windows reports a transient PermissionError while another process has just
#: replaced the file and still holds it (antivirus, a reader's handle). Without
#: a retry ``save_file`` reads "unreadable" and refuses to save (#2142).
_RETRY_TRANSIENT_READS = os.name == "nt"


def _read_bounded_text(path: Path) -> str:
    """The file's text, or ``ValueError`` when it exceeds the shared config cap.

    An oversized settings file is corrupt, not a reason to buffer gigabytes at
    start-up; callers already treat ``ValueError`` as corrupt (#693).
    """
    limit = config_read.MAX_CONFIG_BYTES
    with open(path, "rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError("settings file exceeds the size limit")
    return data.decode("utf-8-sig")  # tolerate the BOM Windows editors add


def _read_text_retrying(path: Path) -> str:
    deadline = time.monotonic() + (2.0 if _RETRY_TRANSIENT_READS else 0.0)
    delay = 0.005
    while True:
        try:
            return _read_bounded_text(path)
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.05)


def _read_object(path: Path) -> dict | None:
    try:
        value = json.loads(_read_text_retrying(path))
    except (OSError, ValueError, RecursionError):  # deeply nested JSON is corrupt, not fatal
        return None
    return value if isinstance(value, dict) else None


def _fsync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    fd = os.open(path, flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_write(path: Path, cfg: dict) -> None:
    # Deliberate Store framing exemption: config save merges only locally
    # changed keys under its sidecar lock and protects unreadable/newer-schema
    # files. The byte-level write is the shared store.replace_bytes (same-dir
    # exclusive 0600 temp, fsync, Windows-safe rename); the directory fsync
    # that orders the rename stays here.
    """Durably replace a config without sharing a temporary pathname."""
    text = json.dumps(cfg, indent=1, ensure_ascii=False, allow_nan=False) + "\n"
    try:
        payload = text.encode("utf-8")
    except UnicodeEncodeError:
        # A non-UTF-8 filename is a lone surrogate (os.fsdecode). Raw UTF-8 cannot hold it and
        # refused every later save; ASCII escapes round-trip it losslessly through json.loads.
        payload = (json.dumps(cfg, indent=1, ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")
    if _already_current(path, payload):
        # Nothing changed (the normal case at every exit): skip two fsyncs, which
        # stall the 1 s shutdown budget when the disk is busy.
        return
    store.replace_bytes(path, payload)
    _fsync_directory(path.parent)


def _already_current(path: Path, payload: bytes) -> bool:
    """True when *path* already holds exactly *payload* with its owner-only mode."""
    try:
        info = path.lstat()          # a symlink is replaced by the write path: never skip
        if not stat.S_ISREG(info.st_mode):
            return False
        if len(payload) != info.st_size:
            return False
        if os.name != "nt" and info.st_mode & 0o777 != 0o600:
            return False
        return path.read_bytes() == payload
    except OSError:
        return False


def _as_current_config(raw: dict | None, defaults: dict) -> dict:
    if raw is None:
        return deepcopy(defaults)
    try:
        migrated, _ = migrate(raw)
    except ConfigSchemaError:
        raise
    except Exception as exc:  # noqa: BLE001 - a buggy migration is re-raised as ConfigSchemaError
        raise ConfigSchemaError("saved settings cannot be migrated") from exc
    config = sanitise_config(migrated, defaults)
    for name, value in migrated.items():
        if name not in defaults:
            config[name] = deepcopy(value)
    config["schema_version"] = SCHEMA_VERSION
    return config


def migrate(raw: dict) -> tuple[dict, int]:
    """Return (migrated copy, original version); never mutates *raw*."""
    version = raw.get("schema_version", 0)
    if type(version) is not int or version < 0:
        raise ConfigSchemaError(f"invalid schema_version {version!r}")
    if version > SCHEMA_VERSION:
        raise ConfigSchemaError(
            f"settings are schema {version}; this release understands {SCHEMA_VERSION}")
    original, data = version, deepcopy(raw)
    while version < SCHEMA_VERSION:
        step = MIGRATIONS.get(version)
        if step is None:
            raise ConfigSchemaError(f"no migration from schema {version}")
        data = step(deepcopy(data))
        if not isinstance(data, dict):
            raise ConfigSchemaError(f"migration from schema {version} returned no mapping")
        version += 1
        data["schema_version"] = version
    return data, original


def _backup(path: Path, label: str) -> bool:
    """Keep one copy of the original; an existing backup is never replaced."""
    target = path.with_name(f"{path.name}.{label}.bak")
    temporary = path.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        if target.exists():
            return False
        # Copy beside the target and publish only a complete, synced file: a full
        # disk must not leave a torn backup that blocks the real one forever.
        shutil.copy2(path, temporary)
        with open(temporary, "rb") as written:
            os.fsync(written.fileno())
        try:
            os.link(temporary, target)   # exclusive: an existing backup is never replaced
        except FileExistsError:
            return False
        except OSError:
            if target.exists():
                return False
            store.promote_file(temporary, target)   # no hard links on this filesystem
    except OSError:
        return False
    finally:
        try:
            temporary.unlink()
        except OSError:
            pass
    return True


def load_file(path: Path, defaults: dict) -> dict:
    """Read, migrate and validate settings; protect the original on failure."""
    path = Path(path)
    key = _path_key(path)
    with _STATE_LOCK:
        _PROTECTED.discard(key)
        _CORRUPT_BACKED_UP.discard(key)
    try:
        raw = json.loads(_read_text_retrying(path))
    except FileNotFoundError:
        return _remember(path, sanitise_config({}, defaults))
    except OSError:
        with _STATE_LOCK:
            _PROTECTED.add(key)  # Unreadable now does not mean worthless.
        return _remember(path, sanitise_config({}, defaults))
    except (ValueError, RecursionError):  # nested-too-deep JSON is corrupt, not fatal
        if _backup(path, "corrupt"):
            with _STATE_LOCK:
                _CORRUPT_BACKED_UP.add(key)
        else:
            with _STATE_LOCK:
                _PROTECTED.add(key)
        return _remember(path, sanitise_config({}, defaults))
    if not isinstance(raw, dict):
        if _backup(path, "corrupt"):
            with _STATE_LOCK:
                _CORRUPT_BACKED_UP.add(key)
        else:
            with _STATE_LOCK:
                _PROTECTED.add(key)
        return _remember(path, sanitise_config({}, defaults))
    try:
        migrated, original = migrate(raw)
    except Exception:  # A buggy migration must never cost the user's settings.  # noqa: BLE001 - a buggy migration must never cost the user's settings
        with _STATE_LOCK:
            _PROTECTED.add(key)
        return _remember(path, sanitise_config(raw, defaults))
    if original < SCHEMA_VERSION:
        _backup(path, f"schema{original}")
    cfg = sanitise_config(migrated, defaults)
    cfg["schema_version"] = SCHEMA_VERSION
    return _remember(path, cfg)


_LAST_SAVE_ERROR = ""


def last_save_error() -> str:
    """Why the most recent ``save_file`` in this process returned False (diagnostics)."""
    return _LAST_SAVE_ERROR


def _refused(reason: str) -> bool:
    global _LAST_SAVE_ERROR
    _LAST_SAVE_ERROR = reason
    return False


def save_file(path: Path, cfg: dict, *, snapshot_only: bool = False) -> bool:
    """Merge this process's changed keys and durably replace the config."""
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        key = _path_key(path)
        with _STATE_LOCK:
            if key in _PROTECTED:
                return _refused("protected: unreadable or newer-schema file")
            may_replace_corrupt = key in _CORRUPT_BACKED_UP
            baseline = deepcopy(_BASELINES.get(key, cfg))
        with _advisory_lock(path):
            raw = _read_object(path)
            if raw is None and path.exists() and not may_replace_corrupt:
                return _refused("existing file unreadable or not a JSON object")
            try:
                disk_config = _as_current_config(raw, baseline)
            except ConfigSchemaError:
                with _STATE_LOCK:
                    _PROTECTED.add(key)
                return _refused("schema error: file cannot be migrated")
            changed = {
                name for name in set(baseline) | set(cfg)
                if baseline.get(name, _MISSING) != cfg.get(name, _MISSING)
            }
            merged = deepcopy(disk_config)
            for name in changed:
                if name in cfg:
                    merged[name] = deepcopy(cfg[name])
                else:
                    merged.pop(name, None)
            merged["schema_version"] = SCHEMA_VERSION
            _atomic_write(path, merged)
        saved_baseline = deepcopy(cfg) if snapshot_only else deepcopy(merged)
        cfg.clear()
        cfg.update(merged)
        with _STATE_LOCK:
            _BASELINES[key] = saved_baseline
            _CORRUPT_BACKED_UP.discard(key)
    except (OSError, TypeError, ValueError) as exc:
        return _refused(f"{type(exc).__name__}: {exc}")
    return True


def refresh_file(path: Path, cfg: dict, defaults: dict) -> bool:
    """Refresh keys untouched locally, preserving unsaved in-memory edits."""
    path = Path(path)
    key = _path_key(path)
    with _STATE_LOCK:
        baseline = deepcopy(_BASELINES.get(key))
        if key in _PROTECTED:
            return False
    if baseline is None:
        return False
    raw = _read_object(path)
    if raw is None:
        return False
    try:
        disk = _as_current_config(raw, defaults)
    except (OSError, ConfigSchemaError, TypeError, ValueError):
        return False
    for name in baseline:
        old = baseline[name]
        if cfg.get(name) == old:
            cfg[name] = deepcopy(disk.get(name, old))
            baseline[name] = deepcopy(disk.get(name, old))
    with _STATE_LOCK:
        _BASELINES[key] = baseline
    return True


WRITER_IDLE_EXIT_S = 2.0


class DebouncedWriter:
    """Coalesce bursty config updates onto one serialized background writer."""

    def __init__(
        self, write: Callable[[dict], bool], *, delay: float = 0.15,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        if delay < 0:
            raise ValueError("debounce delay cannot be negative")
        self._write = write
        self._delay = delay
        self._on_error = on_error
        self._condition = threading.Condition()
        self._pending: tuple[int, dict, float] | None = None
        self._sequence = 0
        self._completed_sequence = 0
        self._last_result = True
        self._running = False
        self._thread: threading.Thread | None = None
        self._scope: task_runtime.Scope | None = None

    def submit(self, cfg: dict) -> int:
        with self._condition:
            self._sequence += 1
            sequence = self._sequence
            self._pending = (sequence, deepcopy(cfg), time.monotonic() + self._delay)
            if (self._thread is None or not self._thread.is_alive()
                    or (self._scope is not None and self._scope.cancelled)):
                runtime = task_runtime.shared()
                scope = runtime.scope()
                thread = runtime.spawn_daemon(
                    "config-writer", scope, self._run,
                    thread_name="smoothcast-config-writer")
                if thread is None:
                    scope.cancel()
                    raise RuntimeError("config writer runtime is closed")
                self._scope = scope
                self._thread = thread
            self._condition.notify_all()
            return sequence

    def _run(self, scope: task_runtime.Scope) -> None:
        try:
            while not scope.cancelled:
                with self._condition:
                    while self._pending is None and not scope.cancelled:
                        if not self._condition.wait(WRITER_IDLE_EXIT_S) and self._pending is None:
                            # Retire atomically with admission; a new submit owns a new scope.
                            if self._thread is threading.current_thread():
                                self._thread = None
                                self._scope = None
                            scope.cancel()
                            return
                    if scope.cancelled:
                        return
                    sequence, cfg, deadline = self._pending
                    remaining = deadline - time.monotonic()
                    if remaining > 0:
                        self._condition.wait(min(remaining, 0.25))
                        continue
                    if self._pending is None or self._pending[0] != sequence:
                        continue
                    self._pending = None
                    self._running = True
                ok = False
                error = None
                try:
                    ok = self._write(cfg)
                except Exception as exc:  # noqa: BLE001 - save failure is reported through on_error
                    error = f"Could not save SmoothCast settings: {exc}"
                if not ok and self._on_error is not None:
                    try:
                        self._on_error(error or "Could not save SmoothCast settings")
                    except Exception:  # noqa: BLE001 - an error callback must not raise
                        pass
                with self._condition:
                    self._completed_sequence = sequence
                    self._last_result = ok
                    self._running = False
                    self._condition.notify_all()
        finally:
            with self._condition:
                if self._thread is threading.current_thread():
                    self._thread = None
                    self._scope = None

    def flush(self, timeout: float | None = 5.0) -> bool:
        """Force pending data now and wait until the current write completes."""
        end = None if timeout is None else time.monotonic() + timeout
        with self._condition:
            target = self._sequence
            if self._pending is not None:
                sequence, cfg, _ = self._pending
                self._pending = (sequence, cfg, time.monotonic())
                self._condition.notify_all()
            while (self._pending is not None or self._running
                   or self._completed_sequence < target):
                remaining = None if end is None else end - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return self._last_result
