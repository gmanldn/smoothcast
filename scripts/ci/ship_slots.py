"""Host-wide cap on concurrent ``agent.py ship`` runs (owner decision, Refs #3271 #2566).

Sixteen simultaneous ships on a 4-core host stalled silently. Ships now take one of
``SMOOTHCAST_SHIP_SLOTS`` (default 3) kernel-lock slots under ``<budget dir>/ship`` and
queue FIFO through ``process_budget``'s ticket files (portable fcntl/msvcrt locks, so a dead
holder or waiter frees its place by itself). An urgent ship (``--urgent`` or
``SMOOTHCAST_SHIP_URGENT=1``) holds a locked marker that makes ordinary waiters stand aside,
so it takes the next free slot. Waiting prints a status line at least every 15 s and a
timeout (default 20 min) is UNVERIFIED, never a pass. Ship's checks and receipts are untouched.
A ship waiting for another ticket's file lease gives its slot up and re-queues at its original
arrival once the lease clears (``Slot``).
"""
from __future__ import annotations

import contextlib
import os
from pathlib import Path
import random
import sys
import time

try:
    from . import process_budget as pb
except ImportError:  # run as a flat module from scripts/ci
    import process_budget as pb

DEFAULT_SLOTS = 3
DEFAULT_WAIT = 20 * 60.0
STATUS_SECONDS = 15.0
POLL_SECONDS = 0.5
HELD_ENV = "SMOOTHCAST_SHIP_SLOT_HELD"  # set while this process holds a slot (nested retries)
TIMEOUT_MESSAGE = "ship queue timeout: UNVERIFIED"


def _env_number(name: str, default, cast):
    try:
        value = cast(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if value > 0 else default


def slot_count() -> int:
    return min(pb.MAX_SLOTS, _env_number("SMOOTHCAST_SHIP_SLOTS", DEFAULT_SLOTS, int))


def wait_seconds() -> float:
    return _env_number("SMOOTHCAST_SHIP_WAIT", DEFAULT_WAIT, float)


def urgent_requested(flag: bool = False) -> bool:
    return bool(flag) or os.environ.get("SMOOTHCAST_SHIP_URGENT", "") not in ("", "0")


def ship_root(root: Path | None = None) -> Path:
    return (Path(root) if root else pb.default_root()) / "ship"


def _live(path: Path) -> bool:
    """True while some process still holds *path*'s lock (a dead holder's lock is gone)."""
    try:
        probe = open(path, "a+b")
    except OSError:
        return False
    if pb._try_lock(probe):
        pb._unlock(probe)
        return False
    probe.close()
    return True


def _urgent_waiting(root: Path, mine: Path | None) -> bool:
    for marker in root.glob("urgent-*"):
        if marker == mine:
            continue
        if _live(marker):
            return True
        with contextlib.suppress(OSError):
            marker.unlink()
    return False


def _position(root: Path, ticket) -> tuple[int, int]:
    tickets = sorted(p for p in root.glob("q-*") if p == ticket.path or _live(p))
    try:
        return tickets.index(ticket.path) + 1, len(tickets)
    except ValueError:
        return 1, max(1, len(tickets))


def _take_slot(root: Path, slots: int):
    for index in range(slots):
        handle = open(root / f"slot-{index}.lock", "a+b")
        try:
            locked = pb._try_lock(handle)
        except BaseException:
            handle.close()
            raise
        if locked:
            with contextlib.suppress(OSError):  # informational only: the kernel lock is the truth
                handle.seek(0)
                handle.truncate()
                handle.write(str(os.getpid()).encode())
                handle.flush()
                handle.seek(0)
            return pb.Permit(handle, index)
        handle.close()
    return None


def acquire(*, urgent: bool = False, slots: int | None = None, wait: float | None = None,
            root: Path | None = None, clock=time.monotonic, sleep=time.sleep,
            say=None, since: int | None = None) -> pb.Permit:
    """Take a ship slot, FIFO; raises ``pb.BudgetWaitExceeded`` after *wait* seconds."""
    slots = slot_count() if slots is None else slots
    wait = wait_seconds() if wait is None else wait
    say = say or (lambda line: print(line, file=sys.stderr, flush=True))
    root = ship_root(root)
    root.mkdir(parents=True, exist_ok=True)
    deadline = clock() + wait
    marker = None
    marker_handle = None
    ticket = None
    if urgent:
        marker = root / f"urgent-{time.time_ns():020d}-{os.getpid()}-{random.randrange(10**6):06d}"
        marker_handle = open(marker, "a+b")
        pb._try_lock(marker_handle)
    else:
        ticket = pb._Ticket(root, since)
    next_status = clock()
    try:
        while True:
            if urgent:
                mine_first = True
            else:
                mine_first = ticket.is_head(root) and not _urgent_waiting(root, None)
            if mine_first:
                permit = _take_slot(root, slots)
                if permit is not None:
                    return permit
            now = clock()
            if now >= deadline:
                raise pb.BudgetWaitExceeded(TIMEOUT_MESSAGE)
            if now >= next_status:
                if urgent:
                    say("ship queued: urgent, waiting for the next free slot")
                else:
                    n, m = _position(root, ticket)
                    say(f"ship queued: position {n} of {m}, waiting for a slot")
                next_status = now + STATUS_SECONDS
            sleep(min(deadline - now, POLL_SECONDS * random.uniform(0.5, 1.0)))
    finally:
        if ticket is not None:
            ticket.drop()
        if marker is not None:
            with contextlib.suppress(OSError):
                marker.unlink()
            with contextlib.suppress(OSError):
                pb._unlock(marker_handle)


class Slot:
    """One ship's slot, which it may give up while it cannot progress and take back.

    ``take`` after ``release`` queues at this ship's original arrival, so later ships do
    not overtake it. No queue ticket is held in between, so it blocks nobody meanwhile.
    """

    def __init__(self, **kwargs):
        self._kwargs = kwargs
        self._since = time.time_ns()
        self.permit: pb.Permit | None = None

    def take(self) -> None:
        if self.permit is None:
            self.permit = acquire(since=self._since, **self._kwargs)

    def release(self) -> None:
        permit, self.permit = self.permit, None
        if permit is not None:
            permit.release()


_current: Slot | None = None


def current() -> Slot | None:
    """The slot this process is shipping under, if any."""
    return _current


@contextlib.contextmanager
def ship_slot(*, urgent: bool = False, **kwargs):
    global _current
    slot = Slot(urgent=urgent, **kwargs)
    slot.take()
    previous, _current = _current, slot
    try:
        yield slot
    finally:
        _current = previous
        slot.release()
