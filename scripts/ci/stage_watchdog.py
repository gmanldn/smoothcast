"""A time limit for each stage of a disposable CI check, with evidence when one stops (#530).

A subprocess timeout is not enough on Windows: after killing the child, Python waits for its
output pipe, which a surviving grandchild can hold open for ever. Here a separate thread acts
while everything is still running: it lists the processes, records the failure, then stops only
the processes this check started. If Python itself is stuck, faulthandler writes where, and exits.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import faulthandler
from pathlib import Path
import platform
import subprocess
import sys
import threading
import time

GRACE = 45.0  # to list, stop and report before faulthandler ends the check
_OURS = ("smoothcast", "msiexec", "ffmpeg", "ffprobe", "python", "py.exe")


class StageTimeout(RuntimeError):
    """A stage passed its limit; the target is in an unknown state and must be discarded."""


def processes() -> Iterator[str]:
    """Every running process, and on Windows its window title: a prompt nobody can answer shows here.

    Only processes this kind of check starts show their arguments; others may hold runner details.
    Each line is given as soon as it is known, because the whole list takes seconds on Windows.
    """
    try:
        import psutil
        for process in psutil.process_iter(["pid", "ppid", "name", "status", "create_time", "cmdline"]):
            info = process.info
            name = info["name"] or "?"
            arguments = " ".join(info["cmdline"] or ()) if name.lower().startswith(_OURS) else ""
            age = time.time() - (info["create_time"] or time.time())
            yield f"{info['pid']:>7} {info['ppid']!s:>7} {age:>7.0f}s {info['status']:<10} {name} {arguments}"
    except Exception as exc:  # noqa: BLE001 - evidence is best effort; the failure itself must still be reported
        yield f"process list incomplete: {type(exc).__name__}: {exc}"
    if platform.system() == "Windows":
        try:
            shown = subprocess.run(["tasklist", "/v", "/fo", "csv"], stdin=subprocess.DEVNULL, capture_output=True,
                                   text=True, errors="replace", timeout=20, check=False)
            yield f"\nWindows and their titles:\n{shown.stdout}"
        except (OSError, subprocess.SubprocessError) as exc:
            yield f"window list unavailable: {exc}"


def stop_own_children() -> list[str]:
    """Kill the descendants of this process, and nothing else."""
    try:
        import psutil
        children = psutil.Process().children(recursive=True)
    except Exception as exc:  # noqa: BLE001 - as above
        return [f"could not list own processes: {exc}"]
    stopped = []
    for child in children:
        try:
            label = f"{child.pid} {child.name()}"
            child.kill()
            stopped.append(label)
        except psutil.Error:
            continue
    return stopped


class Stages:
    """Runs named stages in order, each with its own limit and all within ``total`` seconds."""

    def __init__(self, report: Path, *, total: float, failed: Callable[[str], None] = lambda stage: None) -> None:
        self._progress = report.with_suffix(".progress.log").open("w", encoding="utf-8")
        self._processes = report.with_suffix(".processes.log")
        self._deadline = time.monotonic() + total
        self._failed = failed
        self._recorded = False

    def _say(self, text: str) -> None:
        line = f"{time.strftime('%H:%M:%S', time.gmtime())} {text}"
        print(line, file=self._progress, flush=True)
        print(line, flush=True)

    def _record(self, stage: str) -> None:
        if not self._recorded:
            self._recorded = True
            self._failed(stage)
            # Flushed line by line: faulthandler may end this process before the list is complete.
            with self._processes.open("w", encoding="utf-8") as evidence:
                print(f"While running: {stage}", file=evidence, flush=True)
                for line in processes():
                    print(line, file=evidence, flush=True)

    @contextmanager
    def stage(self, name: str, limit: float) -> Iterator[None]:
        limit = max(1.0, min(limit, self._deadline - time.monotonic()))
        expired = threading.Event()

        def expire() -> None:
            expired.set()
            self._say(f"TIMED OUT {name}: over {limit:.0f} seconds")
            self._record(name)
            self._say(f"stopped: {', '.join(stop_own_children()) or 'nothing of ours was running'}")

        self._say(f"started {name} (limit {limit:.0f} seconds)")
        began = time.monotonic()
        timer = threading.Timer(limit, expire)
        timer.daemon = True
        faulthandler.dump_traceback_later(limit + GRACE, exit=True, file=self._progress)
        timer.start()
        try:
            yield
        except BaseException as exc:
            timer.cancel()
            if expired.is_set():
                raise StageTimeout(f"{name} passed its limit of {limit:.0f} seconds: {exc}") from exc
            self._say(f"FAILED {name} after {time.monotonic() - began:.0f} seconds: {type(exc).__name__}")
            self._record(name)
            raise
        timer.cancel()
        if expired.is_set():
            raise StageTimeout(f"{name} passed its limit of {limit:.0f} seconds")
        self._say(f"passed {name} in {time.monotonic() - began:.0f} seconds")

    def close(self) -> None:
        """The check is over; a stuck clean-up before this point is still cut short."""
        faulthandler.cancel_dump_traceback_later()
        self._progress.close()


if __name__ == "__main__":
    sys.exit("import this module; it is not a command")
