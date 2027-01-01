"""Bounded, seekable local rendition preparation (#5032).

Worker-only primitive. Callers must resolve and authorize a complete queue
source, supply a private job directory and revalidate access before serving.
This module does not expose HTTP routes, control receivers or alter queues.
"""
from __future__ import annotations

import errno
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import guest_messages
import portal_media
import portal_media_clock
import portal_local_route
import process_priority

MAX_BYTES = 2 * 1024**3
MAX_SECONDS = 900.0
MIN_FREE = 128 * 1024**2
# File demuxers only; never auto-detect playlists, concat scripts or manifests.
DEMUXERS = "mov,matroska,webm,avi,asf,mpegts,mpeg,flv,mp3,aac,flac,ogg,wav,aiff,mpegvideo,m4v,loas"
PROFILE = "local-mp4-v1"
# 507 Insufficient Storage: the host ran out of room, which is capacity and never
# a media defect, so the browser can act on it rather than blame the file (#5144).
STORAGE_STATUS = 507


def storage_exhaustion(exc: BaseException) -> bool:
    """Whether *exc* is positively a shortage of storage, not a media defect (#5144)."""
    if isinstance(exc, portal_media.MediaError):
        return exc.status == STORAGE_STATUS
    return getattr(exc, "errno", None) in (errno.ENOSPC, getattr(errno, "EDQUOT", -1))


def route_args(route, kind) -> list[str]:
    """Explicit stream mapping for one trusted route, or ``ValueError``.

    A lossless copy keeps every selected packet; anything else re-encodes the
    same chosen streams. Both paths share this one validation, so a route can
    never be accepted by one caller and rejected by another (#5030).
    """
    if not isinstance(route, portal_local_route.Route) or kind not in {"audio", "video"}:
        raise ValueError("invalid local rendition route")
    if route.mode == "remux":
        return portal_local_route.copy_args(route, kind)
    return portal_local_route.select_args(route, kind)


def rendition_key(content_sha256: str, kind: str, *, route=None) -> str:
    """Stable key for already verified full-content digest, not a sampled hash."""
    if (not isinstance(content_sha256, str) or len(content_sha256) != 64
            or any(c not in "0123456789abcdef" for c in content_sha256)
            or kind not in {"audio", "video"}):
        raise ValueError("invalid rendition identity")
    profile = PROFILE
    if route is not None:
        route_args(route, kind)
        profile = (f"local-remux-mp4-v1:{route.video_index}:{route.audio_index}"
                   if route.mode == "remux" else
                   f"local-transcode-mp4-v{2 if route.audio_index is not None else 1}:"
                   f"{route.video_index}:{route.audio_index}")
    return hashlib.sha256(f"{profile}:{kind}:{content_sha256}".encode("ascii")).hexdigest()


def profile_mode(route=None) -> str:
    """How :func:`command` produces this profile: the default one always re-encodes."""
    return "transcode" if route is None else route.mode


def command(ffmpeg: str, source: Path, target: Path, kind: str, max_bytes: int, *, route=None) -> list[str]:
    """A complete, ordinary MP4/M4A with fast-start, never an unseekable pipe."""
    if kind not in {"audio", "video"} or type(max_bytes) is not int or not 0 < max_bytes <= MAX_BYTES:
        raise ValueError("invalid rendition profile")
    if not source.is_absolute() or not target.is_absolute() or source == target:
        raise ValueError("invalid rendition paths")
    args = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
            "-protocol_whitelist", "file", "-format_whitelist", DEMUXERS,
            "-threads", "2", "-i", "file:" + str(source),
            "-map_metadata", "-1", "-map_chapters", "-1", "-sn", "-dn"]
    if route is None:
        args += (["-map", "0:V:0", "-map", "0:a:0?"] if kind == "video"
                 else ["-vn", "-map", "0:a:0"])
    else:
        args += route_args(route, kind)
    if route is None or route.mode == "transcode":
        if kind == "video":
            args += ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                     "-vf", portal_media.BROWSER_VIDEO_SCALE, "-threads", "2",
                     "-c:a", "aac", "-ac", "2", "-b:a", "160k"]
        else:
            args += ["-c:a", "aac", "-ac", "2", "-b:a", "192k"]
    return args + ["-fs", str(max_bytes), "-movflags", "+faststart", "-f", "mp4", str(target),
                   *(portal_media_clock.WHOLE_SOUND if kind == "video" and portal_media_clock.no_index(source) else [])]


def _generation(path: Path) -> str:
    handle, size = portal_media.open_regular(path)
    with handle:
        if size <= 0:
            raise portal_media.MediaError(409, "Local media is empty")
        return portal_media.file_generation(os.fstat(handle.fileno()))


def verified_digest(source: Path, expected_generation: str, *, cancelled=lambda: False,
                    timeout=120.0, max_bytes=64 * 1024**3, clock=time.monotonic) -> str:
    """Worker-only full SHA-256 of a freshly owner-resolved complete source.

    Do not use sampled library content keys as byte identity. Check the open
    descriptor before and after hashing and check the current path again before
    returning. The caller must still revalidate queue authority before serving.
    """
    source = Path(source)
    if (not source.is_absolute() or type(max_bytes) is not int or max_bytes <= 0
            or not 0 < timeout <= MAX_SECONDS):
        raise ValueError("invalid source verification limits")
    deadline = clock() + timeout
    if cancelled():
        raise portal_media.MediaError(409, "Local source verification cancelled")
    handle, size = portal_media.open_regular(source)
    digest = hashlib.sha256()
    with handle:
        if size <= 0 or size > max_bytes:
            raise portal_media.MediaError(413, "Local source exceeds verification limits")
        if portal_media.file_generation(os.fstat(handle.fileno())) != expected_generation:
            raise portal_media.MediaError(409, "Local media changed before verification")
        remaining = size
        while remaining:
            if cancelled() or clock() >= deadline:
                raise portal_media.MediaError(503, "Local source verification interrupted")
            chunk = handle.read(min(1024**2, remaining))
            if not chunk:
                raise portal_media.MediaError(409, "Local media changed during verification")
            digest.update(chunk)
            remaining -= len(chunk)
        if (cancelled() or clock() >= deadline
                or portal_media.file_generation(os.fstat(handle.fileno())) != expected_generation):
            raise portal_media.MediaError(409, "Local media changed during verification")
    if _generation(source) != expected_generation or cancelled() or clock() >= deadline:
        raise portal_media.MediaError(409, "Local media changed during verification")
    return digest.hexdigest()


def prepare(source: Path, directory: Path, kind: str, expected_generation: str, *,
            cancelled=lambda: False, max_bytes=MAX_BYTES, timeout=MAX_SECONDS,
            popen=subprocess.Popen, clock=time.monotonic, route=None) -> Path:
    """Create a job-private complete rendition; remove failed/partial output.

    This is a blocking worker primitive, not an HTTP or UI-thread entrypoint.
    The returned path belongs to the caller, which must manage retention.
    No cache hit may be inferred merely from a path or file generation.
    """
    source, directory = Path(source), Path(directory)
    if (not source.is_absolute() or not directory.is_absolute() or directory.is_symlink()
            or not directory.is_dir() or kind not in {"audio", "video"}
            or type(max_bytes) is not int or not 2 * 1024**2 <= max_bytes <= MAX_BYTES
            or not 0 < timeout <= MAX_SECONDS):
        raise ValueError("invalid preparation arguments")
    if route is not None:
        route_args(route, kind)
    if cancelled() or _generation(source) != expected_generation:
        raise portal_media.MediaError(409, "Local media changed before preparation")
    ffmpeg = portal_media.ffmpeg_path()
    if ffmpeg is None:
        raise portal_media.MediaError(503, "FFmpeg is unavailable")
    if shutil.disk_usage(directory).free < max_bytes + MIN_FREE:
        # Capacity is positively absent: report that, not an unavailable service.
        raise portal_media.MediaError(STORAGE_STATUS, guest_messages.NO_SPACE)
    with portal_media.transcode_slot():
        # A unique private directory prevents overwriting an existing source
        # or following a pre-existing output symlink. Never publish a partial.
        job = Path(tempfile.mkdtemp(prefix="local-rendition-", dir=directory))
        target = job / "media.mp4"
        proc = None
        success = False
        try:
            deadline = clock() + timeout
            proc = popen(command(ffmpeg, source, target, kind, max_bytes, route=route),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True,
                         **process_priority.launch_kwargs())
            process_priority.lower(proc)
            while proc.poll() is None:
                if (cancelled() or clock() >= deadline
                        or (target.exists() and target.stat().st_size >= max_bytes)):
                    raise portal_media.MediaError(503, "Local preparation cancelled or resource limit reached")
                try:
                    proc.wait(timeout=.1)
                except subprocess.TimeoutExpired:
                    continue
            # FFmpeg may exit zero after -fs truncates output. Reject output
            # near the limit conservatively rather than serve a clipped film.
            if (proc.returncode or cancelled() or not target.is_file() or target.is_symlink()
                    or not 0 < target.stat().st_size < max_bytes - 1024**2):
                if not cancelled() and shutil.disk_usage(directory).free < MIN_FREE:
                    # The encoder ran out of room, so the media is not at fault.
                    raise portal_media.MediaError(STORAGE_STATUS, guest_messages.NO_SPACE)
                raise portal_media.MediaError(422, "Could not prepare complete local media")
            if _generation(source) != expected_generation:
                raise portal_media.MediaError(409, "Local media changed during preparation")
            success = True
            return target
        except OSError as exc:
            if storage_exhaustion(exc):
                raise portal_media.MediaError(STORAGE_STATUS, guest_messages.NO_SPACE) from None
            raise portal_media.MediaError(503, "Local preparation unavailable") from None
        finally:
            if proc is not None:
                portal_media._reap(proc)
            if not success:
                shutil.rmtree(job, ignore_errors=True)
