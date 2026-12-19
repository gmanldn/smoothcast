"""Supervisor adapter for the encoder (ARCH-04, #692 slice). GTK-free.

``EncoderSupervised`` satisfies ``supervisor.Service`` for an ffmpeg encode owned
elsewhere. ``start`` runs an injected launcher and treats a falsy result as a
recorded failure (like ``MeshSupervised``); ``healthy`` is "the process is still
running"; ``stop`` runs the owner's stop and then guarantees the encoder process
is reaped (terminate, then kill) so no orphan ffmpeg survives a supervised stop.
"""
from __future__ import annotations

import ctypes
import signal
import subprocess
import sys
from typing import Any, Callable


def die_with_parent() -> None:
    """``preexec_fn`` for the encoder child: SIGKILL it if its parent dies (Linux).

    A SIGKILLed supervisor cannot run stop(), so the kernel reaps the child
    instead. No-op where prctl(PR_SET_PDEATHSIG) is unavailable.
    """
    if not sys.platform.startswith("linux"):
        return
    try:
        ctypes.CDLL(None, use_errno=True).prctl(1, int(signal.SIGKILL), 0, 0, 0)
    except (OSError, AttributeError):
        pass


class EncoderSupervised:
    def __init__(self, start: Callable[[], Any], stop: Callable[[], None],
                 process: Callable[[], Any], *, grace: float = 2.0) -> None:
        self._start, self._stop, self._process, self._grace = start, stop, process, grace

    def start(self) -> None:
        if self._start() is False:
            raise RuntimeError("encoder did not start")

    def healthy(self) -> bool:
        proc = self._process()
        return proc is not None and proc.poll() is None

    def stop(self) -> None:
        proc = self._process()
        try:
            self._stop()
        finally:
            self._reap(proc)

    def _reap(self, proc: Any) -> None:
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=self._grace)
        except (OSError, subprocess.SubprocessError):
            try:
                proc.kill()
                proc.wait(timeout=self._grace)
            except (OSError, subprocess.SubprocessError):
                pass
