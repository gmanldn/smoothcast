"""Bounded, seekable local rendition preparation (#5032).

Worker-only primitive. Callers must resolve and authorize a complete queue
source, supply a private job directory and revalidate access before serving.
This module does not expose HTTP routes, control receivers or alter queues.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import portal_media
import process_priority

MAX_BYTES = 2 * 1024**3
MAX_SECONDS = 900.0
MIN_FREE = 128 * 1024**2
# File demuxers only; never auto-detect playlists, concat scripts or manifests.
DEMUXERS = "mov,matroska,webm,avi,asf,mpegts,mpeg,flv,mp3,aac,flac,ogg,wav,aiff"
PROFILE = "local-mp4-v1"


def rendition_key(content_sha256: str, kind: str) -> str:
    """Stable key for already verified full-content digest, not a sampled hash."""
    if (not isinstance(content_sha256, str) or len(content_sha256) != 64
            or any(c not in "0123456789abcdef" for c in content_sha256)
            or kind not in {"audio", "video"}):
        raise ValueError("invalid rendition identity")
    return hashlib.sha256(f"{PROFILE}:{kind}:{content_sha256}".encode("ascii")).hexdigest()


def command(ffmpeg: str, source: Path, target: Path, kind: str, max_bytes: int) -> list[str]:
    """A complete, ordinary MP4/M4A with fast-start, never an unseekable pipe."""
    if kind not in {"audio", "video"} or type(max_bytes) is not int or not 0 < max_bytes <= MAX_BYTES:
        raise ValueError("invalid rendition profile")
    if not source.is_absolute() or not target.is_absolute() or source == target:
        raise ValueError("invalid rendition paths")
    args = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
            "-protocol_whitelist", "file", "-format_whitelist", DEMUXERS,
            "-threads", "2", "-i", "file:" + str(source),
            "-map_metadata", "-1", "-map_chapters", "-1", "-sn", "-dn"]
    if kind == "video":
        args += ["-map", "0:V:0", "-map", "0:a:0?", "-c:v", "libx264",
                 "-preset", "veryfast", "-pix_fmt", "yuv420p",
                 "-vf", "scale='min(1280,iw)':-2", "-threads", "2",
                 "-c:a", "aac", "-ac", "2", "-b:a", "160k"]
    else:
        args += ["-vn", "-map", "0:a:0", "-c:a", "aac", "-ac", "2", "-b:a", "192k"]
    return args + ["-fs", str(max_bytes), "-movflags", "+faststart", "-f", "mp4", str(target)]


def _generation(path: Path) -> str:
    handle, size = portal_media.open_regular(path)
    with handle:
        if size <= 0:
            raise portal_media.MediaError(409, "Local media is empty")
        return portal_media.file_generation(os.fstat(handle.fileno()))


def prepare(source: Path, directory: Path, kind: str, expected_generation: str, *,
            cancelled=lambda: False, max_bytes=MAX_BYTES, timeout=MAX_SECONDS,
            popen=subprocess.Popen, clock=time.monotonic) -> Path:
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
    if cancelled() or _generation(source) != expected_generation:
        raise portal_media.MediaError(409, "Local media changed before preparation")
    ffmpeg = portal_media.ffmpeg_path()
    if ffmpeg is None:
        raise portal_media.MediaError(503, "FFmpeg is unavailable")
    if shutil.disk_usage(directory).free < max_bytes + MIN_FREE:
        raise portal_media.MediaError(503, "Not enough space for local preparation")
    with portal_media.transcode_slot():
        # A unique private directory prevents overwriting an existing source
        # or following a pre-existing output symlink. Never publish a partial.
        job = Path(tempfile.mkdtemp(prefix="local-rendition-", dir=directory))
        target = job / "media.mp4"
        proc = None
        success = False
        try:
            deadline = clock() + timeout
            proc = popen(command(ffmpeg, source, target, kind, max_bytes),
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
                raise portal_media.MediaError(422, "Could not prepare complete local media")
            if _generation(source) != expected_generation:
                raise portal_media.MediaError(409, "Local media changed during preparation")
            success = True
            return target
        except OSError:
            raise portal_media.MediaError(503, "Local preparation unavailable") from None
        finally:
            if proc is not None:
                portal_media._reap(proc)
            if not success:
                shutil.rmtree(job, ignore_errors=True)
