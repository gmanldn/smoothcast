"""Bounded FFprobe execution, independent of the playback session and index."""
from __future__ import annotations

import json
import subprocess
import threading
import time

from async_jobs import UserFacingError
import media_tools
import process_identity


class StreamError(RuntimeError):
    pass


class StreamPreparationError(StreamError, UserFacingError):
    """An expected playback preparation failure with copy safe to display."""


def _ffprobe_cancellable(args: list[str], cancel: threading.Event, timeout: float = 30):
    """Run FFprobe as a killable child for speculative queue metadata reads."""
    if cancel.is_set():
        raise StreamError("Next-item prewarm cancelled")
    try:
        proc = subprocess.Popen(
            args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=process_identity.tagged_environment("probe"),
        )
    except OSError as exc:
        raise StreamError(f"ffprobe could not be started: {exc}") from exc
    deadline = time.monotonic() + timeout
    while True:
        if cancel.is_set():
            try:
                proc.terminate()
            except OSError:
                pass
            try:
                proc.communicate(timeout=1)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                proc.communicate()
            raise StreamError("Next-item prewarm cancelled")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            try:
                proc.kill()
            except OSError:
                pass
            proc.communicate()
            raise StreamPreparationError("ffprobe timed out while reading this file", code="media.probe_failed")
        try:
            stdout, stderr = proc.communicate(timeout=min(0.1, remaining))
            # communicate has reaped the child, but cancellation may have
            # arrived while it was returning. Never publish cancelled metadata.
            if cancel.is_set():
                raise StreamError("Next-item prewarm cancelled")
            return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)
        except subprocess.TimeoutExpired:
            continue


MATROSKA_SUFFIXES = frozenset({".mkv", ".webm"})


def _browser_demuxer_args(suffix: str = ".mp4") -> list[str]:
    """One fixed demuxer per container family; never ffprobe's content sniffing."""
    # The loopback relay answers each request with one bounded window (#7954);
    # without reconnect-at-EOF ffmpeg treats the window's end as the end of the
    # media and silently decodes only the first block.
    window = ["-reconnect", "1", "-reconnect_at_eof", "1", "-reconnect_delay_max", "2"]
    if suffix in MATROSKA_SUFFIXES:
        return ["-protocol_whitelist", "http,tcp", *window, "-f", "matroska,webm"]
    return ["-protocol_whitelist", "http,tcp", *window, "-f", "mov",
            "-enable_drefs", "0", "-use_absolute_path", "0"]


def _run_ffprobe_json(input_name: str, *, cancel: threading.Event | None,
                      browser: bool = False, suffix: str = ".mp4") -> dict:
    try:
        args = [media_tools.resolve_media_tool("ffprobe"), "-v", "error"]
        if browser:
            args += _browser_demuxer_args(suffix)
        args += ["-print_format", "json", "-show_format", "-show_streams",
                 "-show_chapters", input_name]
        result = (_ffprobe_cancellable(args, cancel) if cancel is not None else
                  subprocess.run(args, capture_output=True, text=True, timeout=30))
    except FileNotFoundError as exc:
        raise StreamPreparationError("ffprobe is not installed or not on PATH", code="ffmpeg.probe_missing") from exc
    except subprocess.TimeoutExpired as exc:
        raise StreamPreparationError("ffprobe timed out while reading this file", code="media.probe_failed") from exc
    except OSError as exc:
        raise StreamError(f"ffprobe could not be started: {exc}") from exc
    if result.returncode != 0:
        raise StreamPreparationError("ffprobe could not read this file", code="media.probe_failed")
    try:
        data = json.loads(result.stdout or "{}")
        if not isinstance(data, dict):
            raise ValueError("ffprobe JSON is not an object")
    except (ValueError, TypeError, AttributeError, ArithmeticError, RecursionError) as exc:
        # ffprobe output is untrusted (damaged file, replaced binary): any
        # malformed shape is one clear error, never a crash in the GTK thread.
        raise StreamError("ffprobe returned unusable data for this file") from exc
    return data
