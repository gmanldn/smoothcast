"""Where SmoothCast finds ffmpeg, ffprobe and ffplay (issue #530).

GTK-free. A source checkout and the Linux/macOS bundles keep the existing
behaviour: the bare tool name, found through PATH. The frozen **Windows**
application is stricter: it only ever runs the copies shipped next to it, at

    <folder holding SmoothCast.exe>/ffmpeg/<tool>.exe

and never falls back to PATH, the registry, MSYS2 or another install. A missing
or replaced sidecar is a clear, catalogued failure (``ffmpeg.bundled_missing``),
not a silent switch to whatever ffmpeg happens to be on the machine.

Callers build argv lists with ``resolve_media_tool``; they never use a shell.
"""
from __future__ import annotations

from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
from typing import Literal

from async_jobs import UserFacingError
import ffmpeg_version
import frozen_runtime

MediaTool = Literal["ffmpeg", "ffprobe", "ffplay"]
TOOLS: tuple[str, ...] = ("ffmpeg", "ffprobe", "ffplay")
SIDECAR_DIR = "ffmpeg"
_POPEN = subprocess.Popen  # the real one: a test's stand-in has no process to limit
MISSING_CODE = "ffmpeg.bundled_missing"
# Limits for ffprobe on untrusted media (#10331), with generous room over long films.
# One allocation; FFmpeg applies it on every system. The largest is one track's index, 24 bytes a
# frame: TrueHD sound has 1,200 frames a second, so 512 MB holds five hours of it in an MP4.
PROBE_BLOCK_BYTES = 512 * 1024 * 1024
# The process's own data, not mapped libraries. A real index takes space in the
# file, so the limit grows with the file; the longest films measured need under 5 times its size.
# Windows and macOS count more for the same film (docs/FFPROBE_BOUNDS_EVIDENCE.md), so they get more.
PROBE_MEMORY_BASE = 256 * 1024 * 1024
PROBE_MEMORY_PER_BYTE = 16
PROBE_MEMORY_MOST = (1024 if sys.platform.startswith("linux") else 1536) * 1024 * 1024  # 12 hours at 60 fps with 8 sound tracks fits


class MediaToolMissing(UserFacingError, FileNotFoundError):
    """A bundled media tool is absent or untrusted.

    Also a ``FileNotFoundError`` so existing "tool not installed" handling at a
    call site keeps degrading the same way it does for a missing PATH tool.
    """

    default_code = MISSING_CODE

    def __init__(self, tool: str, detail: str = "") -> None:
        UserFacingError.__init__(
            self, f"SmoothCast's built-in {tool} is missing. Reinstall SmoothCast.",
            detail=detail or None, code=MISSING_CODE,
        )


def _strict() -> bool:
    """True only in a frozen Windows build, the one place PATH is never trusted."""
    return bool(getattr(sys, "frozen", False)) and sys.platform == "win32"


def _install_root() -> Path:
    """The one layout contract: sidecars sit beside the frozen executables."""
    return frozen_runtime.install_root()


def _check_name(name: str) -> str:
    if name not in TOOLS:
        raise ValueError(f"unknown media tool: {name!r}")
    return name


def _bundled(name: str) -> Path:
    """Absolute, verified path of a shipped tool, or raise ``MediaToolMissing``."""
    root = _install_root().resolve()
    candidate = root / SIDECAR_DIR / f"{name}.exe"
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        raise MediaToolMissing(name, f"Expected {candidate.name} in the {SIDECAR_DIR} folder.") from None
    if resolved != candidate or not resolved.is_file():
        raise MediaToolMissing(name, "The file is not where SmoothCast installed it.")
    return resolved


def resolve_media_tool(name: MediaTool) -> str:
    """Return what to put at argv[0]: the bare name, or the trusted shipped path."""
    _check_name(name)
    return str(_bundled(name)) if _strict() else name


def find_media_tool(name: MediaTool) -> str | None:
    """Like ``shutil.which`` for a media tool; never searches PATH when strict."""
    _check_name(name)
    if not _strict():
        return shutil.which(name)
    try:
        return str(_bundled(name))
    except MediaToolMissing:
        return None


def _ffprobe_at(args: list[str]) -> int:
    """Where ffprobe is in *args*: after the isolation launcher, if there is one; -1 for none."""
    return next((at for at, arg in enumerate(args)  # "ffprobe.EXE" from Windows' PATH
                 if re.split(r"[/\\]", arg)[-1].casefold() in ("ffprobe", "ffprobe.exe")), -1)


def limited_probe(args: list[str]) -> list[str]:
    """*args* with ffprobe's largest allocation limited; ffprobe may follow an isolation launcher."""
    at = _ffprobe_at(args)
    return [*args[:at + 1], "-max_alloc", str(PROBE_BLOCK_BYTES), *args[at + 1:]] if at >= 0 else args


def probe_memory(source: str) -> int:
    """How much memory ffprobe may use for *source*; the most for anything but a local file."""
    try:
        size = os.stat(source.removeprefix("file:")).st_size
    except (OSError, ValueError):
        return PROBE_MEMORY_MOST
    return min(PROBE_MEMORY_BASE + PROBE_MEMORY_PER_BYTE * size, PROBE_MEMORY_MOST)


def start_limited(args: list[str], limit: int) -> list[str]:
    """*args* as the system must be given them for its own memory limit: only newer macOS needs this."""
    if sys.platform != "darwin":
        return args
    import process_memory
    return process_memory.mac_command(args, limit)


def limit_memory(proc: subprocess.Popen, limit: int) -> bool:
    """Limit a just-started child's data memory, and that of anything it starts; never raises.

    Set from outside because ``preexec_fn`` is unsafe in a threaded process. Until it applies,
    only the ``limited_probe`` limit holds; memory already in use counts afterwards. Linux and
    Windows refuse memory beyond the limit; on macOS the child is stopped soon after passing it.

    Linux: a child of an isolation launcher gets this limit only if it starts later, so there too
    ``limited_probe`` is the one limit to rely on. Windows: the launcher is left alone. Its own job
    allows 2 GB for everything in it and ends with it.
    """
    pid = getattr(proc, "pid", None)
    if not isinstance(pid, int):
        return False
    try:
        if sys.platform.startswith("linux"):
            import resource
            hard = resource.prlimit(pid, resource.RLIMIT_DATA)[1]
            limit = limit if hard == resource.RLIM_INFINITY else min(limit, hard)
            resource.prlimit(pid, resource.RLIMIT_DATA, (limit, limit))
            return True
        if sys.platform in ("win32", "darwin") and isinstance(proc, _POPEN):
            import process_memory
            if sys.platform == "darwin":
                return proc.poll() is None and process_memory.watch(proc, limit)
            return _ffprobe_at(list(map(str, proc.args))) < 1 and process_memory.limit_in_job(proc, limit)
    except (OSError, ValueError, TypeError):  # already finished, or not ours to limit
        pass
    return False


def probe() -> dict:
    """Headless report for support/CI: every tool resolved or missing. Runs nothing."""
    tools: dict[str, str | None] = {name: find_media_tool(name) for name in TOOLS}  # type: ignore[arg-type]
    return {"strict": _strict(), "tools": tools, "ok": all(tools.values())}


def report(*, run=subprocess.run) -> dict:
    """Headless payload check for ``SmoothCastCLI --_smoothcast-media-probe`` (#530).

    Runs only ``<tool> -version`` with a short timeout: no media, display or
    receiver. Paths are omitted so the output is safe in a support bundle.
    """
    tools: dict[str, dict] = {}
    for name in TOOLS:
        entry: dict = {"found": False, "version": "", "ok": False}
        tools[name] = entry
        try:
            path = find_media_tool(name)  # type: ignore[arg-type]
            if path is None:
                entry["problem"] = "missing"
                continue
            entry["found"] = True
            result = run([path, "-version"], stdin=subprocess.DEVNULL, capture_output=True,
                         text=True, encoding="utf-8", errors="replace", timeout=5, check=False)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            entry["problem"] = type(exc).__name__
            continue
        lines = (result.stdout or "").strip().splitlines()
        entry["version"] = lines[0].strip()[:120] if lines else ""
        entry["ok"] = result.returncode == 0 and bool(entry["version"])
        if name == "ffmpeg" and entry["ok"]:
            parsed = ffmpeg_version.parse_version(entry["version"])
            entry["ok"] = parsed is not None and parsed >= ffmpeg_version.MINIMUM
            if not entry["ok"]:
                entry["problem"] = "needs FFmpeg 5.0 or newer"
    return {"strict": _strict(), "tools": tools, "ok": all(e["ok"] for e in tools.values())}
