"""Bounded FFprobe execution, independent of the playback session and index."""
from __future__ import annotations

import functools
import json
import os
import pathlib
import signal
import subprocess
import sys
import threading
import time
from typing import Any

from async_jobs import UserFacingError as UserFacingError
import media_tools
from media_probe_slots import (  # noqa: F401 - callers use these through this module
    _PLAYBACK_SLOT, BUSY, SLOT_WAIT_SECONDS, ProbeBusy, StreamError, StreamPreparationError, _slot,
    in_background)
import process_identity
import task_runtime


MAX_JSON_DEPTH = 16
MAX_JSON_NODES = 200_000


def check_json_shape(data: object, max_depth: int = MAX_JSON_DEPTH,
                     max_nodes: int = MAX_JSON_NODES) -> None:
    """Refuse hostile ffprobe JSON by nesting depth and node count, without recursion.

    Real ffprobe output is a few levels deep; the byte cap bounds size but not
    shape, so a small deeply nested or very wide document is rejected here.
    """
    stack = [(data, 1)]
    nodes = 0
    while stack:
        value, depth = stack.pop()
        nodes += 1
        if depth > max_depth or nodes > max_nodes:
            raise ValueError("ffprobe JSON is too deeply nested or too large")
        if isinstance(value, dict):
            stack.extend((child, depth + 1) for child in value.values())
        elif isinstance(value, list):
            stack.extend((child, depth + 1) for child in value)


_INDEX_ENTRY_BYTES = 24  # FFmpeg's size for one frame in a stream's index
UNREADABLE = "This file can't be read. It may be damaged."


def check_index(data: dict) -> None:
    """Refuse a file the probe could not fully read within its memory limit, before anything plays it."""
    streams = [s for s in data.get("streams") or () if isinstance(s, dict)]
    counts = {n: int(s["nb_frames"]) for n, s in enumerate(streams) if str(s.get("nb_frames", "")).isdecimal()}
    # A small file gets only the base memory, so an index near that size may not have been read either.
    surely_read = min(media_tools.PROBE_BLOCK_BYTES, media_tools.PROBE_MEMORY_BASE)
    if (sum(counts.values()) * _INDEX_ENTRY_BYTES > surely_read
            and any("start_time" not in streams[n] for n in counts)):
        raise StreamPreparationError(UNREADABLE, code="media.probe_failed")


def _env_limit(name: str, default: int) -> int:
    try:
        return max(1024, int(os.environ.get(name, default)))
    except ValueError:
        return default


# Documented maxima (override with the environment variables named here).
MAX_STDOUT_BYTES = _env_limit("SMOOTHCAST_PROBE_MAX_STDOUT", 32 * 1024 * 1024)
MAX_STDERR_TAIL = _env_limit("SMOOTHCAST_PROBE_MAX_STDERR", 64 * 1024)
_CHUNK = 65536
_REAP_SECONDS = 2.0
_LIMIT_MESSAGE = "ffprobe output exceeded the safe size limit for this file"


def _kill_tree(proc) -> None:
    """Kill the owned child (and its own session group on POSIX); never others."""
    try:
        pid = getattr(proc, "pid", None)
        if (sys.platform == "win32" and type(pid) is int and pid > 1
                and isinstance(proc, subprocess.Popen)):
            taskkill = pathlib.Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
            try:
                result = subprocess.run(
                    [str(taskkill), "/PID", str(pid), "/T", "/F"], timeout=4, check=False,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if result.returncode == 0:
                    return
            except (OSError, subprocess.SubprocessError):
                pass
        # getattr: killpg/SIGKILL do not exist on Windows (portability ratchet #265).
        killpg = getattr(os, "killpg", None)
        sigkill = getattr(signal, "SIGKILL", None)
        if killpg and sigkill and pid and getattr(proc, "_sc_group", False):
            killpg(pid, sigkill)
        else:
            proc.kill()
    except (OSError, ProcessLookupError):
        try:
            proc.kill()
        except OSError:
            pass


def _drain(stream, sink: bytearray, cap: int, tail: bool, over: threading.Event) -> None:
    """Read chunks until EOF; keep at most ``cap`` bytes (head or tail)."""
    try:
        while True:
            chunk = stream.read(_CHUNK)
            if not chunk:
                return
            if tail:
                sink += chunk
                if len(sink) > cap:
                    del sink[:len(sink) - cap]
            else:
                room = cap - len(sink)
                sink += chunk[:max(room, 0)]
                if len(chunk) > room:
                    over.set()
                    return
    except (OSError, ValueError):
        return


def _drain_scoped(stream, sink: bytearray, cap: int, tail: bool, over: threading.Event,
                  _scope: task_runtime.Scope) -> None:
    _drain(stream, sink, cap, tail, over)


def _ffprobe_cancellable(args: list[str], cancel: threading.Event, timeout: float = 30,
                         max_stdout: int | None = None, max_stderr: int | None = None,
                         cwd: str | os.PathLike[str] | None = None):
    """Run FFprobe as a killable child with bounded memory, output, deadline and reaping.

    At most two background probes and one for playback run at once; *timeout* starts after the wait.
    """
    if cancel.is_set():
        raise StreamError("Next-item prewarm cancelled")
    with _slot(_PLAYBACK_SLOT, SLOT_WAIT_SECONDS, cancel):
        return _run_bounded(args, cancel, timeout, max_stdout, max_stderr, cwd)


def _run_bounded(args: list[str], cancel: threading.Event, timeout: float, max_stdout: int | None,
                 max_stderr: int | None, cwd: str | os.PathLike[str] | None):
    cap_out = MAX_STDOUT_BYTES if max_stdout is None else max_stdout
    cap_err = MAX_STDERR_TAIL if max_stderr is None else max_stderr
    kwargs: dict[str, Any] = {}
    if os.name == "posix":
        kwargs["start_new_session"] = True
    memory = media_tools.probe_memory(os.path.join(cwd or "", args[-1]))
    try:
        proc = subprocess.Popen(
            media_tools.start_limited(media_tools.limited_probe(args), memory), stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd,
            env=process_identity.tagged_environment("probe"), **kwargs,
        )
    except OSError as exc:
        raise StreamError(f"ffprobe could not be started: {exc}") from exc
    media_tools.limit_memory(proc, memory)
    setattr(proc, "_sc_group", bool(kwargs))
    out, err, over = bytearray(), bytearray(), threading.Event()
    runtime = task_runtime.shared()
    scope = runtime.scope()
    readers: list[threading.Thread] = []
    for name, stream, sink, cap, tail, flag in (
            ("probe-stdout", proc.stdout, out, cap_out, False, over),
            ("probe-stderr", proc.stderr, err, cap_err, True, threading.Event())):
        thread = runtime.spawn_daemon(
            name, scope, functools.partial(_drain_scoped, stream, sink, cap, tail, flag),
            thread_name=f"sc-{name}")
        if thread is None:  # runtime shut down: leave nothing running
            scope.cancel()
            _kill_tree(proc)
            proc.wait()
            for s in (proc.stdout, proc.stderr):
                if s is not None:
                    s.close()
            raise StreamError("ffprobe could not be started: the task runtime is shut down")
        readers.append(thread)
    deadline = time.monotonic() + timeout
    failure: Exception | None = None
    try:
        while True:
            if cancel.is_set():
                failure = StreamError("Next-item prewarm cancelled")
            elif over.is_set():
                failure = StreamPreparationError(_LIMIT_MESSAGE, code="media.probe_limit")
            elif time.monotonic() >= deadline:
                failure = StreamPreparationError("ffprobe timed out while reading this file", code="media.probe_failed")
            if failure is not None:
                break
            if proc.poll() is not None:
                break
            readers[0].join(0.05)
    finally:
        scope.cancel()
        if failure is not None or proc.poll() is None:
            _kill_tree(proc)
        try:
            proc.wait(timeout=_REAP_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        # A descendant may still hold a pipe: bounded join, then close ours.
        end = time.monotonic() + _REAP_SECONDS
        for t in readers:
            t.join(max(0.0, end - time.monotonic()))
        if any(t.is_alive() for t in readers):
            _kill_tree(proc)  # owned session group: ends the pipe holders
            end = time.monotonic() + _REAP_SECONDS
            for t in readers:
                t.join(max(0.0, end - time.monotonic()))
        for s in (proc.stdout, proc.stderr):
            if any(t.is_alive() for t in readers):
                break  # never block closing under a stuck reader (daemon thread)
            try:
                if s is not None:
                    s.close()
            except (OSError, ValueError):
                pass
    if failure is None and over.is_set():
        failure = StreamPreparationError(_LIMIT_MESSAGE, code="media.probe_limit")
    if failure is None and cancel.is_set():
        failure = StreamError("Next-item prewarm cancelled")
    if failure is not None:
        raise failure
    return subprocess.CompletedProcess(
        args, proc.returncode, bytes(out).decode("utf-8", "replace"),
        bytes(err).decode("utf-8", "replace"))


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
                      browser: bool = False, suffix: str = ".mp4", formats: str = "") -> dict:
    """With *formats*, a local file is read only as one of these, and never another file it names."""
    try:
        args = [media_tools.resolve_media_tool("ffprobe"), "-v", "error"]
        if browser:
            args += _browser_demuxer_args(suffix)
        if formats:
            args += ["-protocol_whitelist", "file", "-format_whitelist", formats]
            input_name = "file:" + input_name
        args += ["-print_format", "json", "-show_format", "-show_streams",
                 "-show_chapters", input_name]
        result = _ffprobe_cancellable(args, cancel if cancel is not None else threading.Event())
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
        check_json_shape(data)
        check_index(data)
    except (ValueError, TypeError, AttributeError, ArithmeticError, RecursionError) as exc:
        # ffprobe output is untrusted (damaged file, replaced binary): any
        # malformed shape is one clear error, never a crash in the GTK thread.
        raise StreamError("ffprobe returned unusable data for this file") from exc
    return data
