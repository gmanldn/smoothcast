"""Which mesh cache files may go: least recently used first, never one in use (#10334)."""
from __future__ import annotations

import os
from pathlib import Path
import stat
import threading
import time
from typing import Callable

import house_verify
import pending_copies

CLAIM_SECONDS = 600.0            # a path handed out lately may be about to join Up Next
_claims: dict[str, float] = {}
_claims_lock = threading.Lock()  # held across "is it claimed?" and the delete


def claim(path: Path) -> bool:
    """Keep ``path`` from eviction while its caller queues or plays it; False if it has gone."""
    now = time.monotonic()
    with _claims_lock:
        for name in [name for name, at in _claims.items() if now - at >= CLAIM_SECONDS]:
            del _claims[name]
        if not path.is_file():
            return False
        _claims[os.path.realpath(path)] = now
        return True


def _unlink_unclaimed(path: Path) -> bool:
    with _claims_lock:
        at = _claims.get(os.path.realpath(path))
        if at is not None and time.monotonic() - at < CLAIM_SECONDS:
            return False
        path.unlink(missing_ok=True)
        return True


UNREADABLE_TRIES = 3             # separate requests that could not read a copy before it is replaced
UNREADABLE_GAP = 5.0             # presses closer together than this meet the same brief fault
_unreadable: dict[str, tuple[int, float]] = {}  # path -> (failed requests, time of the last one)
_replaced: set[str] = set()      # removed as unreadable, and not read successfully since


def readable(path: Path) -> None:
    """``path`` was read in full: forget any earlier trouble with it."""
    if _unreadable or _replaced:
        name = os.path.realpath(path)
        _unreadable.pop(name, None)
        _replaced.discard(name)


def discard_unreadable(path: Path, keep: Callable[[], set[str] | None]) -> str:
    """Remove a copy that keeps failing to be read; "" once it has gone, else why it stays (#10351).

    One call per request to copy the film. A copy in use, or that may be, is never removed.
    """
    problem = "The saved copy of that film could not be read"
    name, now = os.path.realpath(path), time.monotonic()
    count, last = _unreadable.get(name, (0, -UNREADABLE_GAP))
    if now - last >= UNREADABLE_GAP:
        count, last = count + 1, now
        _unreadable[name] = (count, last)
    if name in _replaced:
        return problem + (", although it was copied again. The disk that keeps these copies may be failing; "
                          "check it on the SmoothCast computer.")
    if count < UNREADABLE_TRIES:
        return problem + ". Try again in a moment. If it keeps failing, SmoothCast will copy the film again."
    held = keep()
    if held is not None and name in {os.path.realpath(p) for p in held}:
        return problem + ", and it is still playing or in Up Next. Remove it from Up Next, then add it again."
    try:
        if held is None or not _unlink_unclaimed(path):
            return problem + ", and SmoothCast can't tell yet whether it is in use. Try again in a few minutes."
    except OSError:
        return problem + " or removed. The disk that keeps these copies may be failing; check it on the SmoothCast computer."
    del _unreadable[name]
    _replaced.add(name)
    return ""


def evict(dest_dir: Path, budget_bytes: int,
          keep: set[str] | Callable[[], set[str] | None] | None = None,
          over: Callable[[bool], None] | None = None) -> list[str]:
    """Delete least-recently-used cached files until under budget; never those in ``keep``.

    A callable ``keep`` is asked again before each delete, and None from it (what is in use
    is unknown) stops the clean-up: over budget is better than a missing film (#10334).
    ``over`` is told whether the cache is still over budget afterwards.
    """
    import mesh_cache_forget  # first use: keep it off the start-up import path
    mesh_cache_forget.clear_leftovers(Path(dest_dir))
    held_now = keep if callable(keep) else lambda: keep or set()
    entries = []
    try:
        listing = list(Path(dest_dir).glob("*"))
    except OSError:
        return []
    for path in listing:
        if path.name.endswith((".part", ".part" + house_verify.MARK)) or pending_copies.owns_file(path.name):
            continue
        try:
            info = path.lstat()      # a link is never a cache file: do not count or follow its target
        except OSError:
            continue                 # vanished mid-scan
        if stat.S_ISREG(info.st_mode):
            entries.append((info.st_mtime, info.st_size, path))
    total = sum(size for _mtime, size, _path in entries)
    removed = []
    for _mtime, size, path in sorted(entries, key=lambda row: row[0]):
        if total <= budget_bytes:
            break
        held = held_now()
        if held is None:
            break
        if os.path.realpath(path) in {os.path.realpath(p) for p in held}:
            continue
        try:
            if not _unlink_unclaimed(path):
                continue
        except OSError:
            continue                 # read-only or busy: a failed trim never fails the fetch
        total -= size
        removed.append(path.name)
    if over is not None:
        over(total > budget_bytes)
    return removed
