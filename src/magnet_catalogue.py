"""Durable local public magnet observations; no network or playback authority."""
from __future__ import annotations

import base64
import re
import sqlite3
import time
import threading
from contextlib import closing
from pathlib import Path

import error_log
import paths
import task_runtime
from cache_privacy import ensure_private_directory

_PROVIDERS = frozenset(("archive", "webtorrent"))
_LICENSE = re.compile(
    r"https?://creativecommons\.org/(?:licenses/(?:by|by-sa)/[1-4]\.0(?:/[a-z]{2})?"
    r"|licenses/publicdomain|publicdomain/(?:zero|mark)/1\.0)/?\Z", re.I)


def identity(value: object) -> bytes | None:
    """Canonical v1 identity only; never accept a raw URI or tracker parameters."""
    if not isinstance(value, str):
        return None
    if re.fullmatch(r"[0-9a-fA-F]{40}", value):
        return bytes.fromhex(value)
    if re.fullmatch(r"[a-zA-Z2-7]{32}", value):
        return base64.b32decode(value.upper())
    return None


class Catalogue:
    """Local storage foundation, called only by authorised catalogue workers."""

    def __init__(self, path: Path, *, clock=time.time):
        self.path = path
        self.clock = clock

    def _connect(self):
        ensure_private_directory(self.path.parent)
        if self.path.is_symlink():
            raise OSError("Catalogue path must not be a symlink")
        db = sqlite3.connect(self.path, timeout=2)
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS observations (
                infohash BLOB NOT NULL, provider TEXT NOT NULL,
                title TEXT NOT NULL, license TEXT NOT NULL, size INTEGER NOT NULL,
                first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL,
                PRIMARY KEY (infohash, provider)) WITHOUT ROWID""")
        except (sqlite3.Error, OSError):
            db.close()
            raise
        return db

    def observe(self, provider: str, rows) -> int:
        """Persist vetted public results, not search terms or arbitrary magnet URLs."""
        if provider not in _PROVIDERS:
            return 0
        now = int(self.clock())
        clean = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            digest = identity(row.get("id"))
            title, license_url, size = row.get("title"), row.get("license"), row.get("size")
            if (digest is None or not isinstance(title, str) or not 1 <= len(title) <= 200
                    or not title.isprintable() or not isinstance(license_url, str)
                    or len(license_url) > 256 or not _LICENSE.fullmatch(license_url)
                    or type(size) is not int or not 0 < size <= 2**63 - 1):
                continue
            clean.append((digest, provider, title, license_url, size, now, now))
        if not clean:
            return 0
        with closing(self._connect()) as db, db:
            db.executemany("""INSERT INTO observations VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(infohash, provider) DO UPDATE SET
                    title = CASE WHEN excluded.last_seen >= last_seen THEN excluded.title ELSE title END,
                    license = CASE WHEN excluded.last_seen >= last_seen THEN excluded.license ELSE license END,
                    size = CASE WHEN excluded.last_seen >= last_seen THEN excluded.size ELSE size END,
                    first_seen = min(first_seen, excluded.first_seen),
                    last_seen = max(last_seen, excluded.last_seen)""", clean)
        return len(clean)

    def lookup(self, value: object) -> list[dict]:
        digest = identity(value)
        if digest is None or not self.path.exists():
            return []
        with closing(self._connect()) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(
                "SELECT provider, title, license, size, first_seen, last_seen "
                "FROM observations WHERE infohash = ? ORDER BY provider", (digest,))]


_WRITE_SLOTS = threading.BoundedSemaphore(8)


def enqueue_observations(provider: str, rows) -> bool:
    """Schedule public observations independently of the search cancellation scope."""
    if provider not in _PROVIDERS or not rows:
        return False
    batch = tuple({key: row.get(key) for key in ("id", "title", "license", "size")}
                  for row in rows if isinstance(row, dict))
    if not batch:
        return False

    def report():
        error_log.log_throttled("magnet-catalogue-write", "Magnet catalogue persistence unavailable",
                                code="magnet_catalogue_write")

    if not _WRITE_SLOTS.acquire(blocking=False):
        report()
        return False

    def write(_scope):
        try:
            Catalogue(paths.state_dir() / "magnet-catalogue" / "catalogue.sqlite").observe(provider, batch)
        except (OSError, sqlite3.Error):
            return False
        return True

    def settled(future):
        _WRITE_SLOTS.release()
        if future.cancelled() or future.exception() is not None or future.result() is not True:
            report()

    try:
        runtime = task_runtime.shared()
        future = runtime.submit("disk", runtime.scope(), write)
    except (RuntimeError, OSError):
        _WRITE_SLOTS.release()
        report()
        return False
    if future is None:
        _WRITE_SLOTS.release()
        report()
        return False
    future.add_done_callback(settled)
    return True
