"""Is a pid this user's own SmoothCast daemon? Shared by launch/attach and the updater (#5567)."""
from __future__ import annotations

import getpass
import json
import os
from collections.abc import Mapping
from pathlib import Path
import subprocess
import sys
import time
from typing import Callable, Optional

ASK_AGAIN_S = 2.0
ProcessInfo = Callable[[int], Optional[tuple[bool, list[str]]]]


def psutil_process_info(pid: int) -> Optional[tuple[bool, list[str]]]:
    """``(owned_by_this_user, argv)`` for a live pid via psutil, else None (gone, unreadable, no psutil)."""
    try:
        import psutil
        proc = psutil.Process(pid)
        argv = proc.cmdline()
        owner = proc.username().replace("\\", "/").rsplit("/", 1)[-1]
    except Exception:  # noqa: BLE001 - NoSuchProcess, AccessDenied, ImportError: identity unproven
        return None
    return owner.lower() == getpass.getuser().lower(), argv


def runtime_process_info(python: str | os.PathLike, env: Mapping[str, str] | None = None) -> ProcessInfo:
    """The same answer from SmoothCast's own Python, for a launcher whose Python has no psutil (#10734)."""
    answers: dict[int, tuple[float, Optional[tuple[bool, list[str]]]]] = {}

    def ask(pid: int) -> Optional[tuple[bool, list[str]]]:
        """Callers poll several times a second; starting a Python each time would compete with a film."""
        known = answers.get(pid)
        if known is None or time.monotonic() - known[0] >= ASK_AGAIN_S:
            reply = fresh(pid)
            known = answers[pid] = (time.monotonic(), reply)
        return known[1]

    def fresh(pid: int) -> Optional[tuple[bool, list[str]]]:
        try:
            reply = subprocess.run([str(python), str(Path(__file__).resolve()), str(int(pid))], env=env,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   timeout=10, check=True).stdout
            owned, argv = json.loads(reply)
        except (OSError, ValueError, TypeError, RecursionError, subprocess.SubprocessError):
            return None
        return owned is True, [str(part) for part in argv]
    return ask


def is_core_process(pid: int, *, cmdline: Callable[[int], list[str]] | None = None,
                    proc_root: Path = Path("/proc"),
                    process_info: ProcessInfo | None = None) -> bool:
    """True only when ``pid`` is this user's own live SmoothCast daemon (#2007, #5567).

    Where ``/proc`` exists the process must be owned by this user and run
    ``sc_core_daemon.py`` (or a frozen build's ``--core``), so a recycled pid or a
    forged endpoint fails closed. Where there is no ``/proc`` (Windows, macOS) the
    same two facts come from ``process_info`` (psutil by default, injectable for
    tests) and anything unreadable fails closed (#6114). ``cmdline`` injects the argv lookup.
    """
    if cmdline is None:
        proc = Path(proc_root) / str(pid)
        if not Path(proc_root).is_dir():
            try:
                info = (process_info or psutil_process_info)(pid)
            except Exception:  # noqa: BLE001 - an injected provider may raise anything; fail closed
                return False
            if info is None or not info[0]:
                return False
            argv = info[1]
            return _is_daemon_argv(argv)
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
    return _is_daemon_argv(argv)


def _is_daemon_argv(argv: list[str]) -> bool:
    return (any(Path(part.replace("\\", "/")).name == "sc_core_daemon.py" for part in argv[1:3])
            or argv[1:2] == ["--core"])


if __name__ == "__main__":  # asked by runtime_process_info
    print(json.dumps(psutil_process_info(int(sys.argv[1]))))
