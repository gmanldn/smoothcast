"""Authenticated media delivery from the host to a room screen.

Two routes, both GTK-free and both bounded:

* **direct** — ranged ``GET``/``HEAD`` of a regular file the browser can decode;
* **transcode** — a progressive fragmented-MP4 stream produced by the host's
  FFmpeg for formats the browser cannot decode. The child process is killed the
  moment the client goes away, at most ``MAX_TRANSCODES`` run at once and they
  run at below-normal priority so the desktop stays responsive.

The caller has already authenticated the participant and resolved an opaque
queue ID to a path on the GTK thread. This module re-validates the file at
open time (regular file, no symlink swap) and never reveals the path.
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import threading
from typing import Any, BinaryIO, Callable, Iterator

import media_activity
import media_tools
import portal_server_films
import process_priority
import server_films
from portal_errors import MediaError as MediaError
from portal_server_films import of_server as of_server

CHUNK = 64 * 1024
MAX_STREAMS = 8
MAX_TRANSCODES = 2
# A browser whose connection broke asks again at once: the slot it held must come free before that is refused.
_HANDOVER = 4.0
MAX_START_SECONDS = 24 * 60 * 60
# Shared browser H.264 geometry: even dimensions, capped width, preserved display ratio.
BROWSER_VIDEO_SCALE = "scale='max(2,trunc(min(1280,iw)/2)*2)':'max(2,round(ih*ow/iw/2)*2)'"
_RANGE = re.compile(r"^bytes=([0-9]{0,18})-([0-9]{0,18})$")
_streams = threading.BoundedSemaphore(MAX_STREAMS)
_transcodes = threading.BoundedSemaphore(MAX_TRANSCODES)


def ffmpeg_path() -> str | None:
    return media_tools.find_media_tool("ffmpeg")


def can_transcode() -> bool:
    return ffmpeg_path() is not None


def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """Return inclusive ``(first, last)`` for a single satisfiable byte range.

    ``None`` means "no Range header, send everything". Raises ``MediaError(416)``
    for a malformed, multi-part or unsatisfiable range.
    """
    if header is None or not header.strip():
        return None
    match = _RANGE.fullmatch(header.strip())
    if match is None:
        raise MediaError(416, "Unsupported range")
    first_text, last_text = match.groups()
    if not first_text and not last_text:
        raise MediaError(416, "Unsupported range")
    if not first_text:                      # suffix range: last N bytes
        count = int(last_text)
        if count <= 0 or size <= 0:
            raise MediaError(416, "Range not satisfiable")
        return max(0, size - count), size - 1
    first = int(first_text)
    last = int(last_text) if last_text else size - 1
    if first >= size or last < first:
        raise MediaError(416, "Range not satisfiable")
    return first, min(last, size - 1)


def open_regular(path: str | os.PathLike[str]) -> tuple[BinaryIO, int]:
    """Open *path* read-only, refusing symlinks, devices and directories."""
    # Windows CRT descriptors must be binary before any read or seek.
    flags = (os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_BINARY", 0))
    try:
        # Windows has no O_NOFOLLOW, so a link would be followed: refuse it explicitly.
        if not hasattr(os, "O_NOFOLLOW") and os.path.islink(path):
            raise MediaError(404, "That media is no longer available")
        fd = os.open(os.fspath(path), flags)
    except OSError:
        raise MediaError(404, "That media is no longer available") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise MediaError(404, "That media is no longer available")
        return os.fdopen(fd, "rb", buffering=0), info.st_size
    except BaseException:  # noqa: BLE001 - close the descriptor then re-raise
        os.close(fd)
        raise


class _Slot:
    """Context manager for a semaphore acquisition that waits *patience* seconds at most."""

    def __init__(self, semaphore: threading.BoundedSemaphore, busy: str, patience: float = 0.0) -> None:
        self._semaphore = semaphore
        self._busy = busy
        self._patience = patience

    def __enter__(self) -> "_Slot":
        if not self._semaphore.acquire(timeout=self._patience):
            raise MediaError(503, self._busy)
        return self

    def __exit__(self, *_exc: object) -> None:
        self._semaphore.release()


def stream_slot() -> _Slot:
    return _Slot(_streams, "The host is serving as many streams as it can")


def transcode_slot(patience: float = 0.0) -> _Slot:
    return _Slot(_transcodes, "The host is already converting the maximum number "
                              "of streams", patience)


def file_generation(info: os.stat_result) -> str:
    """Opaque, cheap change detector for one open file; not a content digest.

    fstat rather than path.stat ties identity to the descriptor being served.
    The file may still change in place without reliable timestamps on unusual
    filesystems; a full digest is intentionally not computed on the hot path.
    """
    identity = (info.st_dev, info.st_ino, info.st_size,
                info.st_mtime_ns, info.st_ctime_ns)
    return hashlib.sha256(repr(identity).encode("ascii")).hexdigest()


@contextmanager
def opened(handler, path) -> Iterator[tuple[Any, int, Callable[[], str]]]:
    """``(file, size, its generation)`` of a queued item, wherever its bytes are."""
    if server_films.parts(path) is not None:
        with portal_server_films.opened(handler, path) as found:
            yield found
        return
    file, size = open_regular(path)
    with file:
        yield file, size, lambda: file_generation(os.fstat(file.fileno()))


def serve_direct(handler, path: str | os.PathLike[str], mime: str, *,
                 head: bool = False,
                 mesh_generation: bool = False,
                 expected_generation: str | None = None,
                 write_headers: Callable[[int, dict], None]) -> None:
    """Send one file (or one byte range of it) to *handler*'s socket."""
    with opened(handler, path) as (file, size, generation):
        if expected_generation is not None and generation() != expected_generation:
            raise MediaError(409, "Local preview source changed")
        try:
            span = parse_range(handler.headers.get("Range"), size)
        except MediaError as exc:
            write_headers(exc.status, {"Content-Range": f"bytes */{size}",
                                       "Content-Length": "0"})
            return
        if span is None:
            first, last, status = 0, size - 1, 200
        else:
            (first, last), status = span, 206
        length = max(0, last - first + 1) if size else 0
        headers = {"Content-Type": mime, "Content-Length": str(length),
                   "Accept-Ranges": "bytes"}
        if mesh_generation:
            headers["X-SmoothCast-Generation"] = generation()
        if status == 206:
            headers["Content-Range"] = f"bytes {first}-{last}/{size}"
        write_headers(status, headers)
        if head or length == 0:
            return
        file.seek(first)
        remaining = length
        with media_activity.shared.serving(_peer(handler)) as sent:
            while remaining > 0:
                chunk = file.read(min(CHUNK, remaining))
                if not chunk:
                    break
                try:
                    handler.wfile.write(chunk)
                except OSError:
                    return
                sent.add(len(chunk))
                remaining -= len(chunk)


def _peer(handler) -> str | None:
    """Who is reading: the connecting address only, never a path, header or cookie."""
    address = getattr(handler, "client_address", None)
    return str(address[0]) if isinstance(address, tuple) and address else None


_NO_INDEX = frozenset({".ts", ".m2ts", ".mts", ".m2t", ".trp", ".mpg", ".mpeg", ".vob"})
_LONGEST_GROUP = 12.0


def run_in(ffmpeg: str, path: str, start: float, source: list[str] | None = None) -> float:
    """How many seconds before *start* FFmpeg must begin, to have the picture ready at *start*.

    Discs and broadcasts have no list of their whole pictures. FFmpeg lands between two of them, and the
    screen stood still on a frame from later on, for up to a whole group of frames. Copying the last
    seconds, which takes about a tenth of a second, tells where the whole picture before *start* is.
    """
    start = min(max(0.0, float(start)), MAX_START_SECONDS)
    if not start or safe_suffix(path) not in _NO_INDEX:
        return 0.0
    back = min(start, _LONGEST_GROUP)
    try:
        listing = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-copyts", "-start_at_zero",
             *(["-ss", f"{start - back:.3f}"] if start > back else []), "-t", f"{back:.3f}", *(source or ["-i", "file:" + os.path.abspath(str(path))]),
             "-map", "0:v:0", "-c", "copy", "-f", "framecrc", "-",
             "-map", "0:a:0?", "-c", "copy", "-f", "null", "-"],        # the file's zero is that of picture and sound together
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=4, check=False).stdout.decode("ascii", "replace")
    except (OSError, subprocess.TimeoutExpired):
        return min(back, 3.0)
    base = re.search(r"^#tb 0: (\d+)/(\d+)", listing, re.MULTILINE)
    tick = int(base[1]) / int(base[2]) if base else 0.0
    whole = [int(row[1]) * tick for row in (line.split(",") for line in listing.splitlines() if "F=0x0" not in line)
             if len(row) > 5 and row[0] == "0" and int(row[2]) * tick <= start]
    return min(start, start - whole[-1] + 0.3) if whole else back


def ffmpeg_command(ffmpeg: str, path: str, kind: str, start: float, early: float = 0.0,
                   source: list[str] | None = None) -> list[str]:
    """Argument list for a progressive fragmented-MP4 stream on stdout.

    *early* comes from ``run_in``; *source* is FFmpeg's input when it is not a file of this computer.
    """
    start = min(max(0.0, float(start)), MAX_START_SECONDS)
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin"]
    if start > early:
        command += ["-ss", f"{start - early:.3f}"]
    # "file:" pins FFmpeg to the local filesystem, whatever the name looks like.
    command += source or ["-i", "file:" + os.path.abspath(str(path))]
    if early:
        command += ["-ss", f"{early:.3f}"]
    if kind == "video":
        command += [
            "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
            "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
            # Frames sent out of order would push the picture two frames behind the sound and the subtitles:
            # this kind of file, begun before its length is known, has no place to say so.
            "-vf", BROWSER_VIDEO_SCALE, "-profile:v", "main", "-bf", "0",
            "-c:a", "aac", "-ac", "2", "-b:a", "160k",
        ]
    else:
        command += ["-vn", "-sn", "-dn", "-map", "0:a:0",
                    "-c:a", "aac", "-ac", "2", "-b:a", "192k"]
    # A piece each second: waiting for a whole group of frames kept a screen black for several seconds.
    command += ["-frag_duration", "1000000", "-movflags", "frag_keyframe+empty_moov+default_base_moof",
                "-f", "mp4", "pipe:1"]
    return command


_REST = 4.0                   # seconds between two tries when the converter died
converting: set[int] = set()  # the encoders at work for a browser, by process


def serve_transcode(handler, path: str | os.PathLike[str], kind: str,
                    start: float, mime: str, *,
                    write_headers: Callable[[int, dict], None],
                    head: bool = False,
                    popen: Callable[..., subprocess.Popen] = subprocess.Popen) -> float:
    """Stream FFmpeg output; the child never outlives the client connection.

    The answer is 0 once the film is done or its viewer left. Otherwise the program died or the film's server was
    lost, which looks just like the end to the viewer: then it is how many seconds to wait between tries to go on."""
    ffmpeg = ffmpeg_path()
    if ffmpeg is None:
        raise MediaError(503, "The host cannot convert media (FFmpeg is missing)")
    # Validate the source exactly as direct play does, then hand FFmpeg the
    # already-checked path rather than any client-supplied string.
    if server_films.parts(path) is None:
        file, _size = open_regular(path)
        file.close()
    if head:
        write_headers(200, {"Content-Type": mime})
        return 0.0
    # Unknown total length, so no Content-Length: the connection closes at end.
    headers = {"Content-Type": mime, "X-Accel-Buffering": "no"}
    away = portal_server_films.ffmpeg_source(handler, path) if server_films.parts(path) else nullcontext((None, bool))
    with transcode_slot(_HANDOVER), away as (source, lost), media_activity.shared.serving(_peer(handler)) as sent:
        early = run_in(ffmpeg, str(path), start, source) if kind == "video" else 0.0
        proc = popen(
            ffmpeg_command(ffmpeg, str(path), kind, start, early, source),
            # FileIO reads available bytes rather than waiting to fill a
            # BufferedReader's 64 KiB request (notably the initial MP4 header).
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, bufsize=0,
            stderr=subprocess.DEVNULL, close_fds=True,
            **process_priority.launch_kwargs())
        process_priority.lower(proc)
        watch = media_activity.when_gone(getattr(handler, "connection", None), proc.kill)
        converting.add(getattr(proc, "pid", 0))
        try:
            assert proc.stdout is not None
            first = proc.stdout.read(CHUNK)
            if not first:
                raise MediaError(502, "The home's media server is not answering. Check that it is on." if lost()
                                 else "The host could not convert that media")
            write_headers(200, headers)
            chunk = first
            while chunk:
                try:
                    handler.wfile.write(chunk)
                except OSError:
                    return 0.0
                sent.add(len(chunk))
                chunk = proc.stdout.read(CHUNK)
            if watch.cancelled:
                return 0.0
            return portal_server_films.rest() if lost() else _REST if proc.wait(timeout=5) else 0.0
        except subprocess.TimeoutExpired:
            return 0.0
        finally:
            watch.cancel()
            converting.discard(getattr(proc, "pid", 0))
            _reap(proc)


def _reap(proc: subprocess.Popen) -> None:
    """Terminate and collect a child; never leave a zombie or an encoder."""
    try:
        if proc.poll() is None:
            proc.kill()
        if proc.stdout is not None:
            proc.stdout.close()
        proc.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass


def safe_suffix(path: str | os.PathLike[str]) -> str:
    return Path(os.fspath(path)).suffix.lower()
