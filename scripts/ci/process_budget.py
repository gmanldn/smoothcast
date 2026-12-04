#!/usr/bin/env python3
"""Host-wide bounded process budget for the agent swarm (issue #2566).

Many worktrees share one machine, so a per-process limit is not enough. Here a
fixed pool of permits is shared across every worktree through OS-held file
locks under one directory: the kernel releases a lock when its holder dies, so
a crashed worker can never leak a permit and no expiry clock is needed.

* ``acquire`` waits a bounded time and raises ``BudgetWaitExceeded``; callers
  must report that as UNVERIFIED, never as a pass or a silent skip.
* ``run_bounded`` runs one command in its own process group under a permit and
  kills the whole group on timeout, so no pytest descendants outlive it.
* POSIX uses ``fcntl.flock``; Windows falls back to ``msvcrt.locking``.

    python3 scripts/ci/process_budget.py [--slots N] [--wait S] [--timeout S] -- CMD...
"""
from __future__ import annotations

import argparse
import contextlib
import math
import os
import random
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from typing import NamedTuple

try:  # POSIX
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]
    import msvcrt

MAX_SLOTS = 8
PERMIT_HELD_ENV = "SMOOTHCAST_PERMIT_HELD"  # set in every run_bounded child: a permit is already held
WORKER_MIB = 600       # memory budgeted per concurrent heavy process
POLL_SECONDS = 0.1
MAX_POLL_SECONDS = 0.5
CLEANUP_SECONDS = 3.0


class BudgetWaitExceeded(TimeoutError):
    """No permit became free inside the bounded wait."""


def default_root() -> Path:
    return Path(os.environ.get("SMOOTHCAST_PROCESS_BUDGET_DIR")
                or Path(tempfile.gettempdir()) / "smoothcast-process-budget")


def default_slots(available_mib: int | None = None, cpus: int | None = None) -> int:
    """Permit count from CPUs and free memory; never below one, never above MAX_SLOTS."""
    if available_mib is None:
        try:
            with open("/proc/meminfo", encoding="ascii") as handle:
                for line in handle:
                    if line.startswith("MemAvailable:"):
                        available_mib = int(line.split()[1]) // 1024
                        break
        except (OSError, ValueError, IndexError):
            available_mib = None
    cpus = cpus or os.cpu_count() or 1
    cap = min(MAX_SLOTS, max(1, cpus // 2))
    if available_mib is not None:
        cap = min(cap, max(1, available_mib // WORKER_MIB))
    return max(1, cap)


def _try_lock(handle) -> bool:
    try:
        if fcntl is not None:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        return False
    return True


def _unlock(handle) -> None:
    try:
        if fcntl is not None:
            fcntl.flock(handle, fcntl.LOCK_UN)
        else:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    finally:
        handle.close()


class Permit:
    """An all-or-nothing reservation; the kernel owns each constituent lock."""

    def __init__(self, handle, index: int):
        self._handles = [(handle, index)]
        self.index = index

    @property
    def indices(self) -> tuple[int, ...]:
        return tuple(index for _, index in self._handles)

    def release(self) -> None:
        handles, self._handles = self._handles, []
        # Closing every file releases its kernel lock even if explicit unlock fails.
        error = None
        for handle, _ in handles:
            try:
                _unlock(handle)
            except OSError as exc:
                error = exc
        if error is not None:
            raise error

    def __enter__(self) -> "Permit":
        return self

    def __exit__(self, *exc) -> None:
        self.release()


class _Ticket:
    """A FIFO queue position: a ``q-<ns>-...`` file whose kernel lock is held while waiting.

    A crashed waiter's lock disappears with its process, so its stale ticket is skipped and
    removed by whoever finds it; no waiter can be blocked behind a dead one.
    """

    def __init__(self, root: Path):
        self.path = root / f"q-{time.time_ns():020d}-{os.getpid()}-{random.randrange(10**6):06d}"
        self.handle = open(self.path, "a+b")
        if not _try_lock(self.handle):  # a fresh unique name; cannot happen, but never queue unfairly
            self.handle.close()
            raise OSError(f"cannot lock ticket {self.path}")

    def is_head(self, root: Path) -> bool:
        for other in sorted(root.glob("q-*")):
            if other == self.path:
                return True
            try:
                probe = open(other, "a+b")
            except OSError:
                continue
            if _try_lock(probe):  # owner is gone: reap it
                try:
                    other.unlink()
                except OSError:
                    pass
                _unlock(probe)
            else:
                probe.close()
                return False
        return True

    def drop(self) -> None:
        try:
            self.path.unlink()
        except OSError:
            pass
        try:
            _unlock(self.handle)
        except OSError:
            pass


def acquire(slots: int | None = None, wait: float = 60.0, root: Path | None = None,
            *, weight: int = 1) -> Permit:
    """Reserve *weight* slots together; never wait while holding a partial reservation."""
    slots = default_slots() if slots is None else slots
    if type(slots) is not int or not 1 <= slots <= MAX_SLOTS:
        raise ValueError(f"slots must be in 1..{MAX_SLOTS}")
    if type(weight) is not int or not 1 <= weight <= MAX_SLOTS:
        raise ValueError(f"weight must be in 1..{MAX_SLOTS}")
    if not math.isfinite(wait) or wait < 0:
        raise ValueError("wait must be finite and nonnegative")
    if weight > slots:
        raise BudgetWaitExceeded(f"requested {weight} permits but capacity is {slots}")
    root = Path(root) if root else default_root()
    root.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait
    ticket = _Ticket(root)
    try:
        return _acquire_in_order(ticket, slots, weight, deadline, root)
    finally:
        ticket.drop()


def _acquire_in_order(ticket: _Ticket, slots: int, weight: int, deadline: float, root: Path) -> Permit:
    delay = POLL_SECONDS
    while True:
        if not ticket.is_head(root):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise BudgetWaitExceeded(f"no {weight} free permit(s) among {slots} within the wait (queued)")
            time.sleep(min(remaining, random.uniform(POLL_SECONDS / 2, POLL_SECONDS)))
            continue
        reservation = None
        complete = False
        try:
            for index in range(slots):
                handle = open(root / f"slot-{index}.lock", "a+b")
                try:
                    locked = _try_lock(handle)
                except BaseException:
                    handle.close()
                    raise
                if not locked:
                    handle.close()
                    continue
                if reservation is None:
                    reservation = Permit(handle, index)
                else:
                    reservation._handles.append((handle, index))
                if len(reservation.indices) == weight:
                    complete = True
                    return reservation
        finally:
            if reservation is not None and not complete:
                reservation.release()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise BudgetWaitExceeded(f"no {weight} free permit(s) among {slots} within the wait")
        # Desynchronise dozens of agents and avoid a constant open/flock storm.
        time.sleep(min(remaining, random.uniform(delay / 2, delay)))
        delay = min(MAX_POLL_SECONDS, delay * 1.5)


class Result(NamedTuple):
    status: str        # ok | failed | timeout | budget-wait (the last two are UNVERIFIED)
    returncode: int | None
    output: str


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, check=False, timeout=CLEANUP_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def _drain_after_kill(proc: subprocess.Popen, partial: bytes | str | None) -> str:
    """Never wait indefinitely on a pipe inherited by an escaped descendant."""
    try:
        out, _ = proc.communicate(timeout=CLEANUP_SECONDS)
        return out or ""
    except subprocess.TimeoutExpired as exc:
        # communicate() returns cumulative output on retry; do not concatenate it.
        captured = exc.output if exc.output is not None else partial
        if isinstance(captured, bytes):
            captured = captured.decode("utf-8", errors="replace")
        # Windows communicate uses a background reader; closing its stream
        # can block on the reader lock. Do not wait for that lock.
        if os.name == "posix" and proc.stdout is not None:
            proc.stdout.close()
        try:
            proc.wait(timeout=CLEANUP_SECONDS)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
        return (captured or "") + "\nUNVERIFIED: process output cleanup incomplete\n"


def run_bounded(cmd: list[str], *, timeout: float, wait: float = 60.0, slots: int | None = None,
                root: Path | None = None, cwd: Path | None = None, weight: int = 1,
                permit: Permit | None = None) -> Result:
    """Run *cmd* under a host-wide permit; the whole process group dies on timeout.

    A caller that already holds a *permit* (a batch running several commands) passes it in:
    it is used, never re-queued for, and left held for the caller to release.
    """
    if permit is None:
        try:
            permit = acquire(slots, wait, root, weight=weight)
        except BudgetWaitExceeded as exc:
            return Result("budget-wait", None, str(exc))
        guard = permit
    else:
        guard = contextlib.nullcontext()
    with guard:
        flags = {"start_new_session": True} if os.name == "posix" else {
            "creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
        proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, env={**os.environ, PERMIT_HELD_ENV: "1"}, **flags)
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            _kill_group(proc)
            return Result("timeout", None, _drain_after_kill(proc, exc.output))
        except BaseException:
            _kill_group(proc)
            raise
        # A finished leader may leave background children; reap the group too.
        if os.name == "posix":
            _kill_group(proc)
        return Result("ok" if proc.returncode == 0 else "failed", proc.returncode, out or "")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--slots", type=int, choices=range(1, MAX_SLOTS + 1))
    parser.add_argument("--weight", type=int, choices=range(1, MAX_SLOTS + 1), default=1)
    parser.add_argument("--wait", type=float, default=60.0)
    parser.add_argument("--timeout", type=float, default=600.0)
    parser.add_argument("cmd", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    cmd = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
    if not cmd:
        parser.error("command required after --")
    if not math.isfinite(args.wait) or args.wait < 0 or not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("wait must be finite and nonnegative; timeout must be finite and positive")
    result = run_bounded(cmd, timeout=args.timeout, wait=args.wait, slots=args.slots, weight=args.weight)
    sys.stdout.write(result.output)
    if result.status in ("timeout", "budget-wait"):
        print(f"UNVERIFIED: {result.status}", file=sys.stderr)
        return 124
    return result.returncode or 0


if __name__ == "__main__":
    raise SystemExit(main())
