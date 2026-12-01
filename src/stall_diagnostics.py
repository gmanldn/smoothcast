"""Field capture for a wedged GTK main loop (#1849).

When the main loop stops answering the window manager's ping, the desktop offers
"Force Quit or Wait" and the app is usually killed uncleanly. ``faulthandler``
can record the exact stacks of every thread at that moment, so the next hang is
diagnosable instead of anonymous.

``faulthandler.dump_traceback_later`` is deliberately **not** armed on a timer:
it fires after the interval whether or not the interpreter is stuck (a healthy
process is dumped too), which would spam the log. Instead the jank watchdog
calls :func:`dump` the moment it detects a real stall, rate-limited and bounded.

This module is GTK-free, takes over no global fault handler and does nothing
until :func:`enable` is called from the GUI startup.
"""
from __future__ import annotations

import faulthandler
import os
from pathlib import Path
import time
from typing import IO

DUMP_INTERVAL_S = 5.0
MAX_LOG_BYTES = 256 * 1024

_stream: IO[bytes] | None = None
_last_dump = 0.0


def _open(path: Path) -> IO[bytes] | None:
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
            path.unlink()
        handle = open(path, "ab", buffering=0)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return handle
    except OSError:
        return None


def enable(path: "str | os.PathLike[str]") -> bool:
    """Route stall captures to a bounded, owner-only file; safe to call once."""
    global _stream
    if _stream is not None:
        return False
    handle = _open(Path(path))
    if handle is None:
        return False
    _stream = handle
    return True


def enabled() -> bool:
    return _stream is not None


def dump(*, tag: str = "stall", now: float | None = None, force: bool = False) -> bool:
    """Append the stacks of every thread, rate-limited and size-bounded.

    Returns True when a capture was written; never raises and never blocks.
    """
    global _last_dump
    stream = _stream
    if stream is None:
        return False
    try:
        if os.fstat(stream.fileno()).st_size > MAX_LOG_BYTES:
            return False
    except OSError:
        return False
    moment = time.monotonic() if now is None else float(now)
    if not force and moment - _last_dump < DUMP_INTERVAL_S:
        return False
    try:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        stream.write(f"\n--- faulthandler: {tag} at {stamp} ---\n".encode("utf-8", "replace"))
        faulthandler.dump_traceback(file=stream, all_threads=True)
    except (OSError, RuntimeError, ValueError):
        return False
    _last_dump = moment
    return True


def enable_default() -> bool:
    """Enable capture at the standard per-user location; never raises.

    Kept here rather than in the GTK controller so the size-ratcheted controller
    does not regrow for a diagnostic.
    """
    try:
        import paths
        return enable(paths.config_dir() / "stalls.log")
    except Exception:  # noqa: BLE001 - diagnostics must never keep the desktop from starting
        return False


def disable() -> None:
    """Stop capture and close the stream (tests, shutdown); never raises."""
    global _stream, _last_dump
    stream, _stream = _stream, None
    _last_dump = 0.0
    if stream is not None:
        try:
            stream.close()
        except OSError:
            pass
