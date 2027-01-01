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
import threading
import sys
import time
from typing import NamedTuple

try:
    from . import temp_base
except ImportError:  # run as a flat script/module from scripts/ci
    import temp_base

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
# Micro lane (#3444): compile, ruff and 1-3 file serial pytest runs. Measured on the
# 4-CPU/8 GiB swarm host (peak process-tree RSS, 1-3 file pytest p50 90 MiB, max 196, n=30):
# see docs/agents/testing.md "Micro lane".
# The cap is enforced: a micro run whose tree RSS exceeds it is killed and rerun under
# an ordinary heavy permit, so the estimate can never overcommit memory.
MICRO_MIB = 320
MICRO_MAX = 4
MICRO_RESERVE_MIB = WORKER_MIB  # headroom kept for one heavy worker's growth
MICRO_TEST_FILES = 3
MICRO_SAMPLE_SECONDS = 0.2
# Tiny lane (#3533): compileall and ruff only. Peak tree RSS measured at 18-31 MiB (ruff over
# all of src, tests and scripts: 31 MiB, 0.9 s). On the micro lane they waited behind 1-3 file
# pytest runs holding every micro slot for tens of seconds; after #3481 every compile/ruff
# UNVERIFIED at ship was such a wait. Same enforced-cap rule: over the cap reruns elsewhere.
TINY_MIB = 96
TINY_MAX = 4


# Advisory wakeups for threads in this process only. Filesystem tickets and
# kernel locks remain the sole authority, including after another process dies.
_local_changed = threading.Condition()
_local_generation = 0


def _reset_local_wakeups():
    global _local_changed, _local_generation
    _local_changed = threading.Condition()
    _local_generation = 0


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_local_wakeups)


def _local_snapshot():
    with _local_changed:
        return _local_generation


def _notify_local_change():
    global _local_generation
    with _local_changed:
        _local_generation += 1
        _local_changed.notify_all()


def _wait_local_change(generation, timeout):
    with _local_changed:
        _local_changed.wait_for(lambda: _local_generation != generation, timeout)


class BudgetWaitExceeded(TimeoutError):
    """No permit became free inside the bounded wait."""


def _account_home() -> Path:
    """The account's real home; tests and sandboxes swap ``HOME``, which must not fork the pool."""
    try:
        import pwd
        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except (ImportError, KeyError, OSError):
        return Path(os.path.expanduser("~"))  # Windows ignores HOME here by design


def default_root() -> Path:
    """One pool per account on a host (#5680).

    It used to live under ``tempfile.gettempdir()``, so every session with its own
    ``TMPDIR`` got a private "host-wide" pool: five pools and about thirty pytest
    processes on a 4-CPU host. Only ``SMOOTHCAST_PROCESS_BUDGET_DIR`` may move it.
    """
    return Path(os.environ.get("SMOOTHCAST_PROCESS_BUDGET_DIR")
                or _account_home() / ".cache" / "smoothcast" / "process-budget")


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
    # One heavy run per two CPUs (#7361): only the snapshot cycle is single-file; agents'
    # bounded runs proceed in parallel. Memory (WORKER_MIB each) and the overload gate in
    # pytest_permit still bound the total.
    cap = min(MAX_SLOTS, max(1, cpus // 2))
    if available_mib is not None:
        cap = min(cap, max(1, available_mib // WORKER_MIB))
    return max(1, cap)


def _mem_available_mib() -> int | None:
    try:
        with open("/proc/meminfo", encoding="ascii") as handle:
            for line in handle:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def micro_slots(available_mib: int | None = None, cpus: int | None = None) -> int:
    """Micro-lane permit count; 0 means unavailable (callers fall back to a heavy permit).

    Unlike ``default_slots`` there is no floor of one: the lane exists only where the
    per-process cap can be enforced (Linux /proc) and memory above one heavy worker's
    reserve covers every micro process at its cap.
    """
    if not os.path.isdir("/proc/self"):
        return 0
    if available_mib is None:
        available_mib = _mem_available_mib()
    if available_mib is None:
        return 0
    cpus = cpus or os.cpu_count() or 1
    # Half the CPUs (#5680): heavy plus micro runs stay below the core count.
    return max(0, min(MICRO_MAX, max(1, cpus // 2), (available_mib - MICRO_RESERVE_MIB) // MICRO_MIB))


def tiny_slots(available_mib: int | None = None, cpus: int | None = None) -> int:
    """Tiny-lane permit count; 0 means unavailable (callers use the micro lane instead)."""
    if not os.path.isdir("/proc/self"):
        return 0
    if available_mib is None:
        available_mib = _mem_available_mib()
    if available_mib is None:
        return 0
    cpus = cpus or os.cpu_count() or 1
    return max(0, min(TINY_MAX, cpus, (available_mib - MICRO_RESERVE_MIB) // TINY_MIB))


def _unwrapped(cmd: list[str]) -> list[str]:
    args = list(cmd)
    while args and Path(args[0]).name in ("nice", "ionice"):  # agent.polite() wrappers
        args = args[1:]
        while args and (args[0].startswith("-") or args[0].isdigit()):
            args = args[1:]
    return args


def tiny_eligible(cmd: list[str]) -> bool:
    """``ruff check``, ``python -m compileall`` or the weak-test delta: short, a few tens of MiB."""
    args = _unwrapped(cmd)
    if not args:
        return False
    if Path(args[0]).name == "ruff":
        return args[1:2] == ["check"]
    # AST-only and 28 MiB (#8387): behind the heavy permit, ship never got a verdict on a busy host.
    if args[1:2] == ["scripts/ci/weak_test_delta.py"]:
        return True
    return "-m" in args[:2] and len(args) > 2 and args[args.index("-m") + 1] == "compileall"


def micro_eligible(cmd: list[str]) -> bool:
    """compileall, ruff, or a serial pytest over at most MICRO_TEST_FILES files."""
    if tiny_eligible(cmd):
        return True
    args = _unwrapped(cmd)
    if not args:
        return False
    module = args[args.index("-m") + 1] if "-m" in args[:2] and len(args) > 2 else None
    if module != "pytest":
        return False
    if any(a.startswith(("-n", "--numprocesses", "--dist", "--tx", "--px")) for a in args):
        return False
    files = {a.split("::")[0] for a in args if a.split("::")[0].endswith(".py")}
    return 1 <= len(files) <= MICRO_TEST_FILES


def tiny_root(root: Path | None = None) -> Path:
    return (Path(root) if root else default_root()) / "tiny"


def micro_root(root: Path | None = None) -> Path:
    """Its own directory: a micro waiter never queues behind a heavy waiter's ticket."""
    return (Path(root) if root else default_root()) / "micro"


def _tree_rss_mib(leader: int) -> int:
    """Summed RSS of *leader*'s process group, its session and every descendant (Linux)."""
    parent: dict[int, int] = {}
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                with open(f"/proc/{name}/stat", encoding="ascii", errors="replace") as handle:
                    parent[int(name)] = int(handle.read().rsplit(")", 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                continue
    members = {leader}
    grew = True
    while grew:  # descendants that started their own session are still charged
        before = len(members)
        members |= {pid for pid, ppid in parent.items() if ppid in members}
        grew = len(members) != before
    for pid in parent:
        try:
            if os.getpgid(pid) == leader:
                members.add(pid)
        except OSError:
            continue
    page = os.sysconf("SC_PAGE_SIZE")
    total = 0
    for pid in members:
        try:
            with open(f"/proc/{pid}/statm", encoding="ascii") as handle:
                total += int(handle.read().split()[1]) * page
        except (OSError, ValueError, IndexError):
            continue
    return total // (1024 * 1024)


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
        self._release(notify=True)

    def _release(self, *, notify: bool) -> None:
        handles, self._handles = self._handles, []
        # Closing every file releases its kernel lock even if explicit unlock fails.
        error = None
        for handle, _ in handles:
            try:
                _unlock(handle)
            except OSError as exc:
                error = exc
        if handles and notify:
            _notify_local_change()
        if error is not None:
            raise error

    def __enter__(self) -> "Permit":
        return self

    def __exit__(self, *exc) -> None:
        self.release()


_TICKET_ATTEMPTS = 100
_WINDOWS_TICKETS = os.name == "nt"
_TICKET_NAMESPACE_WAIT = 10.0


@contextlib.contextmanager
def _ticket_namespace(root: Path):
    """Windows cannot unlink open files. Serialize queue namespace changes there.

    The guard is kernel-owned (released on crash) and never held while waiting
    for a permit. POSIX keeps the existing lock-and-unlink algorithm.
    """
    if not _WINDOWS_TICKETS:
        yield
        return
    handle = open(root / ".queue-namespace.lock", "a+b")
    locked = False
    try:
        deadline = time.monotonic() + _TICKET_NAMESPACE_WAIT
        while not (locked := _try_lock(handle)):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise BudgetWaitExceeded("timed out acquiring the ticket namespace guard")
            time.sleep(min(0.01, remaining))
        yield
    finally:
        if locked:
            _unlock(handle)
        else:
            handle.close()


def _is_same_file(handle, path: Path) -> bool:
    """True while *path* still names the file *handle* has open (not reaped and unlinked)."""
    try:
        named = os.stat(path)
    except OSError:
        return False
    held = os.fstat(handle.fileno())
    return (named.st_dev, named.st_ino) == (held.st_dev, held.st_ino)


class _Ticket:
    """A FIFO queue position: a ``q-<ns>-...`` file whose kernel lock is held while waiting.

    A crashed waiter's lock disappears with its process, so its stale ticket is skipped and
    removed by whoever finds it; no waiter can be blocked behind a dead one.
    """

    def __init__(self, root: Path, since: int | None = None):
        """*since* (ns) keeps the FIFO place of a waiter that arrived earlier and stepped out."""
        # Between open() and the lock a new ticket looks exactly like a dead waiter's, so a
        # concurrent is_head() may lock it and unlink it (#3598). Losing that race either
        # fails our lock (the reaper holds it) or leaves us holding an unlinked file; both
        # only mean "take a fresh ticket". Never queue on a file nobody else can see.
        with _ticket_namespace(root):
            for _ in range(_TICKET_ATTEMPTS):
                path = root / f"q-{since or time.time_ns():020d}-{os.getpid()}-{random.randrange(10**6):06d}"
                handle = open(path, "a+b")
                if not _try_lock(handle):
                    handle.close()
                    continue
                if _is_same_file(handle, path):
                    self.path, self.handle = path, handle
                    return
                _unlock(handle)
        raise OSError(f"cannot take a queue ticket in {root} after {_TICKET_ATTEMPTS} attempts")

    def is_head(self, root: Path) -> bool:
        with _ticket_namespace(root):
            for other in sorted(root.glob("q-*")):
                if other == self.path:
                    return True
                try:
                    probe = open(other, "r+b")  # never recreate a vanished ticket
                except FileNotFoundError:
                    continue
                except OSError:
                    return False  # unable to prove this earlier waiter is dead
                if not _try_lock(probe):
                    probe.close()
                    return False
                if _WINDOWS_TICKETS:
                    # No creator or reaper can enter the namespace until
                    # this stale handle is closed AND its name is removed.
                    _unlock(probe)
                try:
                    other.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    # Fail closed if another process still holds the file open.
                    if _WINDOWS_TICKETS:
                        return False
                finally:
                    if not _WINDOWS_TICKETS:
                        _unlock(probe)
        return True

    def drop(self) -> None:
        try:
            with _ticket_namespace(self.path.parent):
                if _WINDOWS_TICKETS:
                    _unlock(self.handle)
                try:
                    self.path.unlink()
                except OSError:
                    pass
        except OSError:
            # An unavailable namespace must not leak our ticket lock or
            # discard the caller's newly acquired permit. A reaper can finish.
            pass
        finally:
            if not self.handle.closed:
                try:
                    _unlock(self.handle)
                except OSError:
                    pass
            _notify_local_change()


def acquire(slots: int | None = None, wait: float = 60.0, root: Path | None = None,
            *, weight: int = 1, clock=None, pause=None) -> Permit:
    """Reserve *weight* slots together; never wait while holding a partial reservation.

    *clock* and *pause(seconds)* replace the monotonic clock and the wait between polls (tests).
    """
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
    clock = clock or time.monotonic
    deadline = clock() + wait
    ticket = _Ticket(root)
    try:
        return _acquire_in_order(ticket, slots, weight, deadline, root, clock=clock, pause=pause)
    finally:
        ticket.drop()


def acquire_micro_session(wait: float, root: Path | None = None) -> Permit | None:
    """A micro permit for a bare pytest session (#3472), or None when the lane is under two slots.

    Sessions queue in their own FIFO (``micro/sessions``) and never take slot 0, so a long
    session can neither queue ahead of nor occupy every slot needed by 10-second ship checks;
    both still draw on the same memory-sized slot count.
    """
    slots = micro_slots()
    if slots < 2:
        return None
    lane = micro_root(root)
    queue = lane / "sessions"
    queue.mkdir(parents=True, exist_ok=True)
    if not math.isfinite(wait) or wait < 0:
        raise ValueError("wait must be finite and nonnegative")
    ticket = _Ticket(queue)
    try:
        return _acquire_in_order(ticket, slots, 1, time.monotonic() + wait, lane, queue=queue, first=1)
    finally:
        ticket.drop()


def _acquire_in_order(ticket: _Ticket, slots: int, weight: int, deadline: float, root: Path,
                      *, queue: Path | None = None, first: int = 0, clock=None, pause=None) -> Permit:
    clock = clock or time.monotonic

    def idle(generation: int, seconds: float) -> None:
        if pause is None:
            _wait_local_change(generation, seconds)
        else:
            pause(seconds)

    delay = POLL_SECONDS
    while True:
        # Snapshot before the authoritative checks: a release between checking
        # and waiting must not be lost. Other processes still use polling.
        generation = _local_snapshot()
        if not ticket.is_head(queue or root):
            remaining = deadline - clock()
            if remaining <= 0:
                raise BudgetWaitExceeded(f"no {weight} free permit(s) among {slots} within the wait (queued)")
            idle(generation, min(remaining, random.uniform(POLL_SECONDS / 2, POLL_SECONDS)))
            continue
        reservation = None
        complete = False
        try:
            for index in range(first, slots):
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
                # A speculative partial acquisition never made capacity available
                # to callers. Avoid waking ourselves and other waiters in a loop.
                reservation._release(notify=False)
        remaining = deadline - clock()
        if remaining <= 0:
            raise BudgetWaitExceeded(f"no {weight} free permit(s) among {slots} within the wait")
        # Desynchronise dozens of agents and avoid a constant open/flock storm.
        idle(generation, min(remaining, random.uniform(delay / 2, delay)))
        delay = min(MAX_POLL_SECONDS, delay * 1.5)


class Result(NamedTuple):
    status: str        # ok | failed, else UNVERIFIED: timeout | budget-wait | interrupted | memory-cap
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


def _stop_group(proc: subprocess.Popen, grace: float) -> None:
    """Kill the group, after asking it to stop and waiting at most *grace* seconds (POSIX)."""
    try:
        if grace > 0 and os.name == "posix":
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=grace)
    except (OSError, subprocess.TimeoutExpired):
        pass
    finally:
        _kill_group(proc)


_live_lock = threading.Lock()
_live: set[subprocess.Popen] = set()
_stopping = threading.Event()


def stop_all() -> None:
    """The owner is being interrupted: start no more children and kill every live group."""
    with _live_lock:
        _stopping.set()
        procs = list(_live)
    for proc in procs:
        _kill_group(proc)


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
                permit: Permit | None = None, rss_cap_mib: int | None = None,
                grace: float = 0.0) -> Result:
    """Run *cmd* under a host-wide permit; the whole process group dies on timeout.

    A caller that already holds a *permit* (a batch running several commands) passes it in:
    it is used, never re-queued for, and left held for the caller to release.
    *grace* is for a command that must undo something first (a git worktree, say): on timeout or
    interruption it gets SIGTERM and that many seconds before the kill.
    With *rss_cap_mib* the process tree is sampled and killed above the cap (status
    ``memory-cap``, never a pass or a test failure). If the Linux sampler is
    unavailable, do not launch a child under an unenforceable cap; the caller
    may retry under an ordinary heavy permit.
    """
    if rss_cap_mib is not None and not os.path.isdir("/proc/self"):
        return Result("memory-cap", None, "RSS accounting unavailable; capped worker not started\n")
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
        with _live_lock:
            if _stopping.is_set():
                return Result("interrupted", None, "")
            proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, env={**temp_base.child_env(), PERMIT_HELD_ENV: "1"}, **flags)
            _live.add(proc)
        try:
            capped = threading.Event()
            capped_detail: list[str] = []
            if rss_cap_mib is not None:
                threading.Thread(target=_watch_rss, args=(proc, rss_cap_mib, capped, capped_detail),
                                 daemon=True).start()
            try:
                out, _ = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                _stop_group(proc, grace)
                return Result("timeout", None, _drain_after_kill(proc, exc.output))
            except BaseException:
                _stop_group(proc, grace)
                raise
            # A finished leader may leave background children; reap the group too.
            if os.name == "posix":
                _kill_group(proc)
            if _stopping.is_set():  # swept by stop_all: not a verdict on the command
                return Result("interrupted", None, out or "")
            if capped.is_set():
                detail = capped_detail[0] if capped_detail else f"process tree exceeded {rss_cap_mib} MiB"
                return Result("memory-cap", None, (out or "") + f"\n{detail}\n")
            return Result("ok" if proc.returncode == 0 else "failed", proc.returncode, out or "")
        finally:
            with _live_lock:
                _live.discard(proc)


def _watch_rss(proc: subprocess.Popen, cap_mib: int, capped: threading.Event,
               detail: list[str] | None = None) -> None:
    """Kill the capped tree above *cap_mib*, or when accounting is lost mid-run.

    A sampler failure must never escape this thread (pytest would report an
    unhandled thread exception) and must never let a capped run pass unenforced.
    """
    def stop(reason: str) -> None:
        if detail is not None:
            detail.append(reason)
        capped.set()
        _kill_group(proc)

    while proc.poll() is None:
        try:
            rss = _tree_rss_mib(proc.pid)
        except (OSError, ValueError):
            stop("RSS accounting unavailable mid-run; capped worker killed")
            return
        if rss > cap_mib:
            stop(f"process tree exceeded {cap_mib} MiB")
            return
        time.sleep(MICRO_SAMPLE_SECONDS)


def run_micro(cmd: list[str], *, timeout: float, wait: float = 60.0, root: Path | None = None,
              cwd: Path | None = None, slots: int | None = None) -> Result:
    """A small check on the memory-capped micro lane, else an ordinary heavy permit.

    Micro capacity zero (no /proc, low memory): the heavy path with the full *wait*.
    Micro queue busy: one immediate heavy attempt, never a second full wait.
    Over the cap: rerun once under a heavy permit, so a heavy test is never misreported.
    compileall/ruff first try the tiny lane; there a busy queue or a cap kill continues
    on the micro path with whatever wait and time remain.
    """
    if not micro_eligible(cmd):
        return run_bounded(cmd, timeout=timeout, wait=wait, root=root, cwd=cwd, slots=slots)
    tiny = tiny_slots() if tiny_eligible(cmd) else 0
    if tiny:
        began = time.monotonic()
        try:
            permit = acquire(tiny, wait, tiny_root(root))
        except BudgetWaitExceeded:
            permit = None
        if permit is not None:
            with permit:
                result = run_bounded(cmd, timeout=timeout, permit=permit, cwd=cwd, rss_cap_mib=TINY_MIB)
            if result.status != "memory-cap":
                return result
        spent = time.monotonic() - began
        wait, timeout = max(0.0, wait - spent), max(1.0, timeout - spent)
    micro = micro_slots()
    if micro == 0:
        return run_bounded(cmd, timeout=timeout, wait=wait, root=root, cwd=cwd, slots=slots)
    started = time.monotonic()
    try:
        permit = acquire(micro, wait, micro_root(root))
    except BudgetWaitExceeded:
        return run_bounded(cmd, timeout=timeout, wait=0, root=root, cwd=cwd, slots=slots)
    with permit:
        result = run_bounded(cmd, timeout=timeout, permit=permit, cwd=cwd, rss_cap_mib=MICRO_MIB)
    if result.status != "memory-cap":
        return result
    remaining = max(1.0, timeout - (time.monotonic() - started))
    return run_bounded(cmd, timeout=remaining, wait=wait, root=root, cwd=cwd, slots=slots)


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
    if result.status in ("timeout", "budget-wait", "interrupted"):
        print(f"UNVERIFIED: {result.status}", file=sys.stderr)
        return 124
    return result.returncode or 0


if __name__ == "__main__":
    raise SystemExit(main())
