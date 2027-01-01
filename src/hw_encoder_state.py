"""Remember that hardware (VAAPI) encoding failed, so later launches skip it.

A non-working VAAPI device otherwise costs a 15 s stall on *every* cast before
the software fallback starts (issue #236). The failure is stored in the cache
directory keyed by everything that could change the outcome — ffmpeg binary,
render device, DRM driver and kernel — so an upgrade re-probes automatically.
A record also expires: one slow start on a busy computer looks exactly like a
broken chip (#10715), so the first failure only skips hardware for minutes and
each failed retry waits longer (``RETRY_AFTER``), up to ``MAX_AGE_SECONDS``.
A chip that never works soon costs one slow start a fortnight. The user can
clear the record with ``smoothcast --reprobe-encoder``.

Pure and GTK-free. Every read is defensive: a missing, corrupt or foreign
record means "not known bad", never an error.
"""
from __future__ import annotations

import os
from pathlib import Path
import platform
import time

import paths

STATE_NAME = "hw_encoder.json"
MAX_AGE_SECONDS = 14 * 24 * 3600
# How long hardware is skipped after the 1st, 2nd, 3rd and every later failure in a row.
RETRY_AFTER = (10 * 60, 3600, 24 * 3600, MAX_AGE_SECONDS)
# An overloaded computer makes a healthy chip miss its deadline, so failures seen
# then never earn the longest wait.
_OVERLOADED_LIMIT = len(RETRY_AFTER) - 1
_SCHEMA = 1


def ffmpeg_identity(find=None) -> str:
    """Identify the ffmpeg build by its binary: path, size and mtime.

    Replacing ffmpeg (a package upgrade) changes this, so the record is
    re-probed. No process is spawned, so this is cheap and hermetic; it never
    raises. ``find`` locates ffmpeg; the default is injected lazily so this core
    module has no import-time dependency on the platform layer (#690).
    """
    try:
        if find is None:
            import media_tools
            find = media_tools.find_media_tool
        found = find("ffmpeg")
        if not found:
            return "missing"
        info = os.stat(found)
        return f"{os.path.realpath(found)}|{info.st_size}|{info.st_mtime_ns}"
    except OSError:
        return "unknown"


def drm_driver(device: str) -> str:
    """Kernel DRM driver name behind a render node, or '' when unknown."""
    try:
        link = Path("/sys/class/drm") / Path(device).name / "device" / "driver"
        return os.path.basename(os.readlink(link))
    except OSError:
        return ""


def current_key(device: str) -> dict[str, str]:
    return {
        "ffmpeg": ffmpeg_identity(),
        "device": str(device),
        "driver": drm_driver(device),
        "kernel": platform.release(),
    }


def host_overloaded() -> bool:
    """More work is waiting than there are processors; False where the system cannot say."""
    try:
        return os.getloadavg()[0] > max(1, os.cpu_count() or 1)
    except (AttributeError, OSError):
        return False


def _failures(record: dict) -> int:
    """Failures in a row; a record from before the count existed is one failure."""
    count = record.get("failures")
    return min(count, len(RETRY_AFTER)) if type(count) is int and count > 0 else 1


def _next_count(record: dict, key: dict[str, str], now: float, overloaded: bool) -> int:
    """The count after one more failure at *now*.

    Nobody reports a hardware success here, so a failure long after the last
    retry was allowed starts again at one.
    """
    try:
        age = now - float(record["failed_at"])
        same = record.get("schema") == _SCHEMA and record["key"] == key
    except (ValueError, KeyError, TypeError):
        return 1
    count = _failures(record)
    wait = RETRY_AFTER[count - 1]
    if not same or not 0 <= age <= wait + MAX_AGE_SECONDS:
        return 1
    if age <= wait:
        return count  # two casts that failed in the same moment are one piece of evidence
    return max(count, min(count + 1, _OVERLOADED_LIMIT if overloaded else len(RETRY_AFTER)))


def is_known_bad(path: Path, key: dict[str, str], now: float | None = None) -> bool:
    """True while hardware is to be skipped: same *key*, and its next retry is not due."""
    import store

    try:
        # Store.read never raises and quarantines a corrupt file, so a bad record
        # reads as "not known bad" and is kept for the owner (#701).
        record = store.Store(path, _SCHEMA).read()
        failed_at = float(record["failed_at"])
        age = (time.time() if now is None else now) - failed_at
        return (record.get("schema") == _SCHEMA and record["key"] == key
                and 0 <= age <= RETRY_AFTER[_failures(record) - 1])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def record_failure(path: Path, key: dict[str, str], now: float | None = None,
                   *, overloaded: bool | None = None) -> bool:
    """Atomically persist a failure; returns False if it cannot be written."""
    import store

    at = time.time() if now is None else now
    busy = host_overloaded() if overloaded is None else overloaded

    def change(record: dict) -> None:
        count = _next_count(record, key, at, busy)
        record.clear()
        record.update(schema=_SCHEMA, key=key, failed_at=at, failures=count)

    return store.Store(path, _SCHEMA).update(change)


def clear(path: Path) -> bool:
    """Forget a recorded failure; True if a record existed and was removed."""
    try:
        Path(path).unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def main(argv: list[str] | None = None) -> int:
    """``smoothcast --reprobe-encoder``: re-test hardware encoding next cast."""
    removed = clear(paths.hls_cache_dir() / STATE_NAME)
    print("Hardware encoder failure record cleared; VAAPI will be tried again on the next cast."
          if removed else "No hardware encoder failure was recorded; nothing to clear.")
    return 0
