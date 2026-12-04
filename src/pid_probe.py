"""Side-effect-free "is this PID running?" probe that works on Windows too (#265).

``/proc/<pid>`` does not exist on Windows or macOS, and ``os.kill(pid, 0)`` on
Windows terminates the process, so each platform needs its own query-only path.
``streamer.pid_alive`` has the same logic; fold it into this module later.
"""
from __future__ import annotations

import os

_STILL_ACTIVE = 259
_QUERY_LIMITED = 0x1000


def _alive_windows(pid: int) -> bool:
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    except (ImportError, AttributeError):  # pragma: no cover - non-Windows
        return False
    handle = kernel32.OpenProcess(_QUERY_LIMITED, False, pid)
    if not handle:
        return False
    try:
        code = wintypes.DWORD()
        return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == _STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        if pid > 0xFFFFFFFF:  # Win32 process ids are DWORDs: no process has this id
            return False
        return _alive_windows(pid)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, OverflowError, ValueError):
        return False
