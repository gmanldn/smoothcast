"""Is a pid this user's own SmoothCast daemon? Shared by launch/attach and the updater (#5567)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable


def is_core_process(pid: int, *, cmdline: Callable[[int], list[str]] | None = None,
                    proc_root: Path = Path("/proc")) -> bool:
    """True only when ``pid`` is this user's own live SmoothCast daemon (#2007, #5567).

    Where ``/proc`` exists the process must be owned by this user and run
    ``sc_core_daemon.py`` (or a frozen build's ``--core``), so a recycled pid or a
    forged endpoint fails closed. Where there is no ``/proc`` (Windows, macOS) the
    liveness test is all that can be asked and this explicitly returns True
    (UNVERIFIED on those hosts). ``cmdline`` injects the argv lookup for tests.
    """
    if cmdline is None:
        proc = Path(proc_root) / str(pid)
        if not Path(proc_root).is_dir():
            return True
        if not proc.is_dir():
            return False
        getuid = getattr(os, "getuid", None)
        if not callable(getuid):
            return False  # cannot prove ownership of a proc-backed process
        try:
            if proc.stat().st_uid != getuid():
                return False
            argv = [part.decode("utf-8", "replace")
                    for part in (proc / "cmdline").read_bytes().split(b"\0") if part]
        except OSError:
            return False
    else:
        argv = cmdline(pid)
    return (any(Path(part.replace("\\", "/")).name == "sc_core_daemon.py" for part in argv[1:3])
            or argv[1:2] == ["--core"])
