"""Bounded FFmpeg release guard for HLS encoding and preflight.

FFmpeg 5.0 is the minimum supported release: -readrate was introduced after
4.4 (July 2021), and scale:force_divisible_by is present in 5.0. Both options
are used by SmoothCast's playback and preflight pipelines. A distro build
suffix is allowed; an undated git snapshot without a release number is not
assumed compatible.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess

from async_jobs import UserFacingError
from ffmpeg_version import MINIMUM, parse_version
import media_tools
import store


# A loaded host can take seconds to start ffmpeg; the answer for one binary
# never changes, so a good result is remembered per executable identity.
VERSION_TIMEOUT = 15
_verified: dict[tuple, tuple[int, int]] = {}
# The app restarts on every update, so the in-memory answer is usually cold on
# the first cast; a busy host then failed that cast on a slow ``-version`` (#2395).
# Verified answers persist under the exact binary identity: any change re-probes.
STORE_NAME = "ffmpeg-verified.json"
STORE_ENTRIES = 8


def _store_path():
    import paths
    return paths.cache_dir() / STORE_NAME


def _persisted(key: tuple) -> tuple[int, int] | None:
    try:
        data = json.loads(_store_path().read_text(encoding="utf-8"))
        for stored_key, version in data["entries"]:
            if tuple(stored_key) == key:
                major, minor = version
                if type(major) is int and type(minor) is int:
                    return major, minor
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return None  # absent or unreadable cache: probe as before
    return None


def _persist(key: tuple, version: tuple[int, int]) -> None:
    path = _store_path()
    try:
        try:
            entries = [e for e in json.loads(path.read_text(encoding="utf-8"))["entries"]
                       if tuple(e[0]) != key]
        except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError):
            entries = []
        entries = [[list(key), list(version)], *entries][:STORE_ENTRIES]
        path.parent.mkdir(parents=True, exist_ok=True)
        store.replace_bytes(path, json.dumps({"_schema": 1, "entries": entries}).encode("utf-8"))
    except (OSError, TypeError, ValueError) as exc:
        # The cache is an optimisation; the probe stays authoritative.
        import error_log
        error_log.log(f"FFmpeg version cache not saved: {type(exc).__name__}",
                      code="ffmpeg.version_cache_unsaved")


class FFmpegVersionError(UserFacingError):
    """FFmpeg is missing, too old or reports an unrecognised build version."""


BURST_MINIMUM = (6, 1)  # -readrate_initial_burst first shipped in FFmpeg 6.1


def initial_burst_args(seconds: int = 10) -> list[str]:
    """Let the first seconds encode at full speed so a cast starts sooner.

    Uses only versions already verified by ``require_supported_ffmpeg`` (run
    before every cast); never spawns a process. Any unknown or older binary
    gets no burst.
    """
    if not _verified or min(_verified.values()) < BURST_MINIMUM:
        return []
    return ["-readrate_initial_burst", str(int(seconds))]


def require_supported_ffmpeg(*, run=None) -> tuple[int, int]:
    """Query once before a cast starts an encoder; no GUI/network interaction."""
    command = [media_tools.resolve_media_tool("ffmpeg"), "-version"]
    cacheable = run is None
    run = run or subprocess.run
    key = None
    if cacheable:
        try:
            real = shutil.which(command[0]) or command[0]
            st = os.stat(real)
            key = (os.path.realpath(real), st.st_dev, st.st_ino,
                   st.st_ctime_ns, st.st_mtime_ns, st.st_size)
        except OSError:
            key = None  # unreadable binary: skip the cache
        if key in _verified:
            return _verified[key]
        if key is not None:
            remembered = _persisted(key)
            if remembered is not None and remembered >= MINIMUM:
                _verified[key] = remembered
                return remembered
    try:
        result = run(
            command, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=VERSION_TIMEOUT, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise FFmpegVersionError(
            "FFmpeg version check timed out because this computer is very busy; try the cast again",
            code="ffmpeg.missing",
        ) from exc
    except OSError as exc:
        raise FFmpegVersionError(
            "FFmpeg is unavailable or cannot start; install FFmpeg 5.0 or newer",
            code="ffmpeg.missing",
        ) from exc
    if result.returncode != 0:
        raise FFmpegVersionError(
            "FFmpeg version check failed; install FFmpeg 5.0 or newer",
            code="ffmpeg.missing",
        )
    version = parse_version(result.stdout)
    if version is None:
        raise FFmpegVersionError(
            "Could not determine the FFmpeg release; install FFmpeg 5.0 or newer "
            "with -readrate and scale:force_divisible_by support",
            code="ffmpeg.too_old",
        )
    if version < MINIMUM:
        raise FFmpegVersionError(
            f"FFmpeg {version[0]}.{version[1]} is too old: "
            "SmoothCast requires FFmpeg 5.0 or newer (-readrate and "
            "scale:force_divisible_by)",
            code="ffmpeg.too_old",
        )
    if key is not None:
        _verified[key] = version
        _persist(key, version)
    return version


def verified_version() -> tuple[int, int] | None:
    """The lowest already-verified FFmpeg release, or None before any probe.

    Reads only the in-process cache populated by ``require_supported_ffmpeg``;
    it never spawns a process, so a diagnostics snapshot can use it freely.
    """
    return min(_verified.values()) if _verified else None


def compensate_limiter_latency(filters: list[str], version: tuple[int, int] | None) -> list[str]:
    """Enable native lookahead compensation only on a verified FFmpeg 5.1+ binary."""
    if version is None or version < (5, 1):
        return list(filters)
    return [part + ":latency=1" if part.startswith("alimiter=")
            and not any(option.startswith("latency=") for option in part.split(":"))
            else part for part in filters]
