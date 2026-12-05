"""Private pnode knowledge: durable, bounded estimates for exact public identities.

A catalogue match is never a verified file fingerprint or a seek permission.
Existing media_index, library_index_v2 and media_catalogue own byte evidence.
Call only from a background metadata worker; SQLite failures are cache misses.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import closing
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time
import threading

import cache_privacy

TTL = 30 * 86400
LIMIT = 10_000
SCHEMA = 1
HOT_LIMIT = 256
HOT_TTL = 300


def identity_key(youtube_id=None, query=None):
    if isinstance(youtube_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{11}", youtube_id):
        return "youtube:" + youtube_id
    if not isinstance(query, tuple) or len(query) != 4:
        return None
    kind, name, a, b = query
    if (kind not in ("film", "episode") or not isinstance(name, str)
            or not 1 <= len(name) <= 200 or any(c in "/\\:@" or not c.isprintable() for c in name)
            or type(a) is not int or type(b) is not int):
        return None
    if kind == "film" and not (1920 <= a <= 2049 and b == 0):
        return None
    if kind == "episode" and not (0 <= a <= 99 and 1 <= b <= 999):
        return None
    return json.dumps((kind, " ".join(name.casefold().split()), a, b), ensure_ascii=True)


def valid(seconds):
    return type(seconds) in (float, int) and math.isfinite(seconds) and 0 < seconds <= 7 * 86400


class MediaKnowledge:
    def __init__(self, path: Path, *, clock=time.time):
        self.path = Path(path)
        self.clock = clock
        self._lock = threading.Lock()
        self._hot = OrderedDict()
        self._counts = dict(ram_hits=0, disk_hits=0, misses=0, writes=0, receiver_hits=0)

    def _connect(self):
        cache_privacy.ensure_private_directory(self.path.parent)
        if self.path.is_symlink():
            raise ValueError("metadata database must not be a symlink")
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        db = sqlite3.connect(self.path, timeout=0.15)
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS estimates_v1 (
                identity TEXT PRIMARY KEY, seconds REAL NOT NULL,
                provenance TEXT NOT NULL, observed_at REAL NOT NULL,
                schema INTEGER NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS estimates_age ON estimates_v1(observed_at, identity)")
        except BaseException:
            db.close()
            raise
        return db

    def statistics(self):
        """Local aggregate counters; no titles, IDs or playback history."""
        with self._lock:
            return {**self._counts, "hot_entries": len(self._hot)}

    def _remember(self, key, seconds, observed_at, now):
        self._hot[key] = (float(seconds), observed_at, now)
        self._hot.move_to_end(key)
        while len(self._hot) > HOT_LIMIT:
            self._hot.popitem(last=False)

    def get(self, key):
        if not isinstance(key, str) or len(key) > 2048:
            return None
        with self._lock:
            now = self.clock()
            cached = self._hot.get(key)
            if cached is not None:
                seconds, observed, loaded = cached
                if 0 <= now - observed < TTL and 0 <= now - loaded < HOT_TTL:
                    self._hot.move_to_end(key)
                    self._counts["ram_hits"] += 1
                    return seconds
                self._hot.pop(key, None)
            try:
                if self.path.is_file():
                    with closing(self._connect()) as db:
                        row = db.execute(
                            "SELECT seconds, observed_at FROM estimates_v1 "
                            "WHERE identity=? AND schema=? AND provenance='provider'",
                            (key, SCHEMA)).fetchone()
                    if row and valid(row[0]) and 0 <= now - row[1] < TTL:
                        self._remember(key, row[0], row[1], now)
                        self._counts["disk_hits"] += 1
                        return float(row[0])
            except (sqlite3.Error, OSError, ValueError, TypeError):
                pass
            self._counts["misses"] += 1
            return None

    def put(self, key, seconds):
        if not isinstance(key, str) or len(key) > 2048 or not valid(seconds):
            return
        with self._lock:
            try:
                now = self.clock()
                with closing(self._connect()) as db, db:
                    db.execute("""INSERT INTO estimates_v1 VALUES (?, ?, 'provider', ?, ?)
                        ON CONFLICT(identity) DO UPDATE SET seconds=excluded.seconds,
                        provenance=excluded.provenance, observed_at=excluded.observed_at,
                        schema=excluded.schema""", (key, float(seconds), now, SCHEMA))
                    db.execute("DELETE FROM estimates_v1 WHERE observed_at < ?", (now - TTL,))
                    db.execute("""DELETE FROM estimates_v1 WHERE identity IN (
                        SELECT identity FROM estimates_v1 ORDER BY observed_at DESC, identity DESC
                        LIMIT -1 OFFSET ?)""", (LIMIT,))
                self._remember(key, seconds, now, now)
                self._counts["writes"] += 1
            except (sqlite3.Error, OSError, ValueError):
                pass  # unavailable knowledge must never interrupt playback

    def remembered_video_duration(self, key):
        """Use only unambiguous finite evidence for an exact public video ID.

        Title/episode variants cannot establish the length of this particular
        encoding. Live receiver samples never establish a finite runtime.
        """
        if not isinstance(key, str) or not re.fullmatch(r"youtube:[A-Za-z0-9_-]{11}", key):
            return None
        rows = self.observations(key)
        if any(row.get("stream_type") == "LIVE" for row in rows if isinstance(row, dict)):
            return None
        durations = {float(row["duration"]) for row in rows if isinstance(row, dict)
                     and row.get("stream_type") == "BUFFERED" and valid(row.get("duration"))}
        if len(durations) != 1:
            return None
        with self._lock:
            self._counts["receiver_hits"] += 1
        return durations.pop()

    def record_observation(self, identity, payload):
        """Keep distinct receiver-reported variants; never populate estimate authority."""
        if not isinstance(identity, str) or len(identity) > 2048 or not isinstance(payload, str) or len(payload) > 4096:
            return False
        try:
            now = self.clock()
            with closing(self._connect()) as db, db:
                db.execute("""CREATE TABLE IF NOT EXISTS receiver_facts_v1 (
                    identity TEXT NOT NULL, facts TEXT NOT NULL, observed_at REAL NOT NULL,
                    PRIMARY KEY(identity, facts))""")
                db.execute("CREATE INDEX IF NOT EXISTS receiver_facts_age ON receiver_facts_v1(observed_at)")
                inserted = db.execute("""INSERT INTO receiver_facts_v1 VALUES (?, ?, ?)
                    ON CONFLICT(identity, facts) DO UPDATE SET observed_at=excluded.observed_at
                    WHERE receiver_facts_v1.observed_at < ?""",
                                      (identity, payload, now, now - 86400)).rowcount
                if inserted:
                    db.execute("""DELETE FROM receiver_facts_v1 WHERE identity=? AND facts IN (
                        SELECT facts FROM receiver_facts_v1 WHERE identity=?
                        ORDER BY observed_at DESC, facts LIMIT -1 OFFSET 8)""", (identity, identity))
                    db.execute("DELETE FROM receiver_facts_v1 WHERE observed_at < ?", (now - TTL,))
                    db.execute("""DELETE FROM receiver_facts_v1 WHERE rowid IN (
                        SELECT rowid FROM receiver_facts_v1 ORDER BY observed_at DESC, rowid DESC
                        LIMIT -1 OFFSET ?)""", (LIMIT,))
            return True
        except (sqlite3.Error, OSError, ValueError):
            return False

    def observations(self, identity):
        """Read local receiver evidence only (never used to grant control)."""
        if not isinstance(identity, str) or not self.path.is_file():
            return []
        try:
            with closing(self._connect()) as db:
                rows = db.execute(
                    "SELECT facts, observed_at FROM receiver_facts_v1 WHERE identity=? "
                    "ORDER BY observed_at DESC LIMIT 8", (identity,)).fetchall()
            return [json.loads(raw) for raw, stamp in rows if 0 <= self.clock() - stamp < TTL]
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return []
