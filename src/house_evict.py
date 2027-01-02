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
