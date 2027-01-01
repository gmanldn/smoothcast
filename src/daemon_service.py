"""Foreground supervision of the boot daemon for an OS service manager (#3720, #2007). GTK-free.

``sc.py --boot`` with ``SMOOTHCAST_BOOT_FOREGROUND=1`` runs the normal verified launch, then
stays attached: the child keeps the service's process group and journal output, a stop
signal is forwarded once, and the exit status tells the manager whether to restart. Also the
graceful-stop request file for Windows, where ``terminate()`` is a hard kill (#3249).
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

import boot_telemetry
import daemon_launch
import daemon_spawn
import ipc_platform
import store

FOREGROUND_ENV = "SMOOTHCAST_BOOT_FOREGROUND"  # an OS service manager owns the daemon
STOP_REQUEST_NAME = "core.stop"
STOP_GRACE_S = 30.0  # the daemon's ordered exit (cast stop, queue save) before a hard kill
RESTART_STATUS = 75  # EX_TEMPFAIL: the daemon left without being asked, so restart it
MAX_REQUEST_BYTES = 4096

def is_windows() -> bool:
    return os.name == "nt"


# -- graceful stop without a console or signal (Windows #3249) -------------------------
def stop_request_path() -> Path:
    return daemon_launch.endpoint_path().with_name(STOP_REQUEST_NAME)


def request_stop(pid: int, *, path: Path | None = None) -> None:
    """Ask the daemon *pid* to run its ordered exit: a private file its loop polls.

    ``terminate()`` on Windows is a hard kill and a detached child has no console for
    ``CTRL_BREAK``. The file lives in the same private directory as the endpoint.
    """
    target = path or stop_request_path()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    store.replace_bytes(target, json.dumps({"pid": pid}).encode("utf-8"), mode=0o600)


def consume_stop_request(path: Path | None = None, *, pid: int | None = None) -> bool:
    """True once (and the file is removed) when a stop was requested for this process."""
    try:
        target = path or stop_request_path()
        data = json.loads(target.read_bytes()[:MAX_REQUEST_BYTES])
    except (OSError, ValueError):
        return False
    asked = data.get("pid") if isinstance(data, dict) else None
    if (isinstance(asked, bool) or not isinstance(asked, int)
            or not ipc_platform.started_as(os.getpid() if pid is None else pid, asked)):
        return False  # someone else's request; never act on it
    try:
        target.unlink()
    except OSError:
        pass
    return True


def stop_process(process: subprocess.Popen) -> None:
    """Graceful stop of a daemon child: SIGTERM, or the stop request file on Windows."""
    if is_windows():
        try:
            request_stop(process.pid)
            return
        except OSError:
            pass  # fall through: a hard stop is better than leaving it behind
        process.terminate()
        return
    process.send_signal(signal.SIGTERM)


# -- foreground supervision (an OS service manager owns this process) -------------------
class StopFlag:
    """A stop request that a signal handler may set.

    ``threading.Event.set`` takes a non-reentrant lock: a second signal that lands while
    the first handler holds it blocks the main thread for good (#9136). This takes no lock.
    """

    _stopped = False

    def set(self) -> None:
        self._stopped = True

    def is_set(self) -> bool:
        return self._stopped

    def wait(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while not self._stopped and (left := deadline - time.monotonic()) > 0:
            time.sleep(min(left, 0.05))
        return self._stopped


def _install_stop_handlers(callback: Callable[[], None]) -> Callable[[], None]:
    """Route SIGINT/SIGTERM (and Windows SIGBREAK) to *callback*; return the restorer."""
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    previous = {}
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        number = getattr(signal, name, None)
        if number is not None:
            previous[number] = signal.signal(number, lambda *_: callback())

    def restore() -> None:
        for number, handler in previous.items():
            signal.signal(number, handler)
    return restore


def supervise(process: subprocess.Popen, requested: StopFlag | threading.Event, *, grace: float = STOP_GRACE_S,
              clock: Callable[[], float] = time.monotonic,
              stop: Callable[[subprocess.Popen], None] = stop_process,
              err: TextIO | None = None,
              note_exit: Callable[..., bool] = boot_telemetry.note_exit) -> int:
    """Stay attached to *process* until it exits; map its exit to a service status.

    A requested stop is forwarded once, then a hard kill after *grace*. A child that
    leaves without being asked (for example the updater's SIGTERM) returns
    ``RESTART_STATUS`` so ``Restart=on-failure`` brings the new build up. A lost singleton
    race keeps ``daemon_launch.ALREADY_RUNNING`` (the unit must not restart-loop on it).
    """
    stream = err or sys.stderr
    sent_at: float | None = None
    killed = False
    while True:
        try:
            code = process.wait(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            pass
        if not requested.is_set():
            continue
        if sent_at is None:
            sent_at = clock()
            stop(process)
        elif not killed and clock() - sent_at >= grace:
            print("SmoothCast: daemon did not stop in time; killing it.", file=stream, flush=True)
            process.kill()
            killed = True
    # Telemetry (#3765): the class of the child's exit and how long the ordered stop took.
    note_exit(code, requested=requested.is_set(),
              shutdown_ms=None if sent_at is None else int((clock() - sent_at) * 1000))
    if killed:
        return 1
    if requested.is_set():
        return 0 if code in (0, -signal.SIGTERM, -signal.SIGINT) else (code if code > 0 else 1)
    if code == 0:
        print("SmoothCast: daemon stopped without a service stop request; restarting.",
              file=stream, flush=True)
        return RESTART_STATUS
    return code if code > 0 else 1


def run_foreground(start: Callable[..., int], command: list[str], *, cwd: Path, env: dict[str, str],
                   opener: Callable[[str], bool] | None, quiet: bool,
                   install: Callable[[Callable[[], None]], Callable[[], None]] = _install_stop_handlers,
                   **supervise_options) -> int:
    """Run *start* (the normal launch, including any exact activation receipt) with an
    attached child, then stay alive supervising it. Returns the service exit status."""
    try:  # a request left by a killed service could name a process ID Windows now gives this one
        stop_request_path().unlink(missing_ok=True)
    except OSError:
        pass  # it still acts only on a matching ID
    requested = StopFlag()
    children: list[subprocess.Popen] = []
    restore = install(requested.set)
    daemon_spawn.attach(children)
    try:
        result = start(command, cwd=cwd, env=env, opener=opener, quiet=quiet)
    finally:
        daemon_spawn.attach(None)
    try:
        if result:
            return result
        if not children:
            print("SmoothCast: no daemon process to supervise.", file=sys.stderr, flush=True)
            return 1
        return supervise(children[0], requested, **supervise_options)
    finally:
        restore()
