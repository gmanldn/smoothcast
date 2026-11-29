"""Stop console children flashing a window from the windowed Windows app (#265).

The GUI exe has no console, so every ``ffmpeg``/``powershell`` child would open
a black console window. ``install`` makes ``subprocess.Popen`` add
``CREATE_NO_WINDOW`` by default, only on Windows and only when the process has
no console of its own (``sys.stdout is None``), so the console CLI is untouched.
Idempotent; callers' own ``creationflags`` are kept and OR-ed.
"""
from __future__ import annotations

import subprocess
import sys

CREATE_NO_WINDOW = 0x08000000


def should_install(platform: str | None = None, stdout=...) -> bool:
    out = sys.stdout if stdout is ... else stdout
    return (platform or sys.platform).startswith("win") and out is None


def install(*, force: bool = False) -> bool:
    """Patch Popen once; returns True when the patch is (now) active."""
    if getattr(subprocess.Popen, "_smoothcast_no_window", False):
        return True
    if not (force or should_install()):
        return False
    original = subprocess.Popen.__init__

    def __init__(self, *args, **kwargs):
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | CREATE_NO_WINDOW
        original(self, *args, **kwargs)

    subprocess.Popen.__init__ = __init__  # type: ignore[method-assign]
    subprocess.Popen._smoothcast_no_window = True  # type: ignore[attr-defined]
    return True
