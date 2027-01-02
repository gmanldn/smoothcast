"""Peer copies in flight, kept on disk so an update restart resumes them (#7903). GTK-free.

``house_fetch`` already resumes from ``<file>.part``; this remembers *which* copies were
wanted and where they should land, so a restart re-queues them instead of dropping them.
Bounded (8 entries), atomic writes, entries expire an hour after
the copy was asked for or last received anything, never raises.
"""
from __future__ import annotations

import json
from pathlib import Path
import threading
import time
from typing import Callable

import store

NAME = "pending-copies.json"
MAX_ENTRIES = 8
MAX_AGE_S = 3600.0
REFRESH_S = 300.0                 # how often a copy that is still arriving renews its entry
_PLACEMENTS = {"append", "next", "now"}
# The room owner is a single process, but recovery timers and completions
# can overlap. Atomic replacement alone cannot protect read-modify-write.
_MUTATIONS = threading.Lock()


def owns_file(name: str) -> bool:
    """Recovery control files are not evictable media, including atomic staging."""
    return name == NAME or (name.startswith(f".{NAME}-") and name.endswith(".tmp"))


def _file(directory: object) -> Path | None:
    return Path(directory) / NAME if directory else None


def load(directory: object, *, now: float | None = None) -> list[dict]:
    try:
        return _read(directory, now)
    except OSError:
        return []


def _read(directory: object, now: float | None = None) -> list[dict]:
    """The usable rows. A journal that is there but cannot be read raises: it is not empty."""
    path = _file(directory)
    if path is None:
        return []
    try:
        rows = json.loads(path.read_text("utf-8"))
    except (FileNotFoundError, ValueError, RecursionError):
        return []
    now = time.time() if now is None else now
    keep = []
    # Permit up to one retention window of backwards clock adjustment, not
    # an unbounded future timestamp. Comparisons also reject NaN/infinity.
    for row in rows if isinstance(rows, list) else []:
        if (isinstance(row, dict) and isinstance(row.get("key"), str)
                and isinstance(row.get("placement"), str) and row["placement"] in _PLACEMENTS
                and type(row.get("at")) in (int, float)
                and now - MAX_AGE_S < row["at"] <= now + MAX_AGE_S):
            keep.append({"key": row["key"], "placement": row["placement"], "at": row["at"],
                         "contributor": row.get("contributor") if isinstance(row.get("contributor"), str) else None})
    return keep[-MAX_ENTRIES:]


def _save(directory: object, rows: list[dict]) -> None:
    path = _file(directory)
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)   # the first copy makes the cache folder
        store.replace_bytes(path, json.dumps(rows[-MAX_ENTRIES:]).encode("utf-8"), durable=False)
    except OSError:
        pass  # best effort: a lost entry only means the copy is not resumed after a restart


def _change(directory: object, key: str, *added: dict) -> None:
    with _MUTATIONS:
        try:
            rows = [r for r in _read(directory) if r["key"] != key]
        except OSError:
            return  # saving now would erase every other copy; missing this one change is smaller
        _save(directory, [*rows, *added])


def add(directory: object, key: str, placement: str, contributor: str | None) -> None:
    _change(directory, key,
            {"key": key, "placement": placement, "contributor": contributor, "at": time.time()})


def remove(directory: object, key: str) -> None:
    _change(directory, key)


def _refresh(directory: object, key: str) -> None:
    with _MUTATIONS:
        try:
            rows = _read(directory)
        except OSError:
            return
        for row in rows:
            if row["key"] == key:       # one that was removed stays removed
                row["at"] = time.time()
                _save(directory, rows)


def keep_alive(directory: object, key: str) -> Callable[[], None]:
    """Call the result whenever bytes arrive: it renews the entry of ``key`` now and then (#10744)."""
    renewed = time.monotonic()

    def arriving() -> None:
        nonlocal renewed
        now = time.monotonic()
        if now - renewed >= REFRESH_S:
            renewed = now
            _refresh(directory, key)
    return arriving
