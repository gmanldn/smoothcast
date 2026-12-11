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
from store import is_sqlite_corruption
from sqlite_observe import metrics as db_metrics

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
    return type(seconds) in (float, int) and 0 < seconds <= 7 * 86400 and math.isfinite(seconds)


# Only file-like finite streams with an explicit byte length and bit rate.
# Adaptive representations do not establish a file's aggregate duration.
_STATIC_MEDIA_TYPES = frozenset({"video/mp4", "video/x-matroska", "video/webm",
                                "video/x-msvideo", "video/quicktime"})


def _finite_file_estimate(facts):
    if (facts.get("stream_type") != "BUFFERED"
            or facts.get("content_type") not in _STATIC_MEDIA_TYPES):
        return None
    size, rate = facts.get("size_bytes"), facts.get("bitrate_bps")
    if (type(size) not in (int, float) or type(rate) not in (int, float)
            or not 0 < size <= 2**53 - 1 or not 0 < rate <= 10**10):
        return None
    seconds = size * 8 / rate
    return float(seconds) if valid(seconds) else None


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
        except BaseException:  # noqa: BLE001 - close SQLite handle before re-raising
            db.close()
            raise
        return db

    def _quarantine_if_corrupt(self, exc):
        """Set a damaged rebuildable cache aside on positive evidence only."""
        if not is_sqlite_corruption(exc):
            return
        try:
            self.path.rename(self.path.with_name(f"{self.path.name}.corrupt-{int(self.clock())}"))
        except OSError:
            pass

    def _read_connect(self):
        """Open existing knowledge without creating files or executing schema DDL."""
        if self.path.is_symlink():
            raise ValueError("metadata database must not be a symlink")
        return sqlite3.connect(self.path.absolute().as_uri() + "?mode=ro",
                               uri=True, timeout=0.15)

    @staticmethod
    def _external_family(db, identity, now):
        """Resolve a title alias to one canonical provider ID, if it is unambiguous."""
        if not isinstance(identity, str):
            return (identity,), False
        names = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
            "('external_metadata_aliases_v1', 'external_metadata_alias_conflicts_v1')")}
        if "external_metadata_aliases_v1" not in names:
            return (identity,), False
        if "external_metadata_alias_conflicts_v1" in names:
            conflict = db.execute("SELECT 1 FROM external_metadata_alias_conflicts_v1 "
                                  "WHERE alias=? AND expires_at>?", (identity, now)).fetchone()
            if conflict:
                return (identity,), True
        row = db.execute("SELECT identity_id FROM external_metadata_aliases_v1 "
                          "WHERE alias=? AND expires_at>?", (identity, now)).fetchone()
        canonical = row[0] if row else identity
        aliases = [item[0] for item in db.execute(
            "SELECT alias FROM external_metadata_aliases_v1 WHERE identity_id=? AND expires_at>? "
            "ORDER BY observed_at DESC, alias LIMIT 64", (canonical, now))]
        return tuple(dict.fromkeys((canonical, identity, *aliases))), False

    def statistics(self):
        """Local aggregate counters; no titles, IDs or playback history."""
        with self._lock:
            return {**self._counts, "hot_entries": len(self._hot)}

    def _remember(self, key, seconds, observed_at, now):
        self._hot[key] = (float(seconds), observed_at, now)
        self._hot.move_to_end(key)
        while len(self._hot) > HOT_LIMIT:
            self._hot.popitem(last=False)

    def peek(self, key):
        """Fresh exact provider evidence in RAM only; never wait for disk work."""
        if not isinstance(key, str) or len(key) > 2048 or not self._lock.acquire(blocking=False):
            return None
        try:
            cached = self._hot.get(key)
            if cached is None:
                return None
            seconds, observed, loaded = cached
            now = self.clock()
            if valid(seconds) and 0 <= now - observed < TTL and 0 <= now - loaded < HOT_TTL:
                self._hot.move_to_end(key)
                return seconds
            return None
        finally:
            self._lock.release()

    def get(self, key):
        if not isinstance(key, str) or len(key) > 2048:
            return None
        with db_metrics.operation("knowledge_get", self._lock):
            now = self.clock()
            lookup_key, external_alias, ambiguous = key, key.startswith("["), False
            direct = self._hot.get(key)
            if direct is not None and 0 <= now - direct[1] < TTL and 0 <= now - direct[2] < HOT_TTL:
                external_alias = False  # a warm exact entry never reopens SQLite for alias resolution
            if external_alias and self.path.is_file():
                try:
                    with closing(self._read_connect()) as db:
                        family, ambiguous = self._external_family(db, key, now)
                    lookup_key = family[0]
                except (sqlite3.Error, OSError, ValueError, TypeError):
                    lookup_key = key
            if ambiguous:
                db_metrics.cache_result("miss")
                self._counts["misses"] += 1
                return None
            cached = self._hot.get(lookup_key)
            if cached is None and lookup_key == key:
                cached = self._hot.get(key)
            if cached is not None:
                seconds, observed, loaded = cached
                if 0 <= now - observed < TTL and 0 <= now - loaded < HOT_TTL:
                    self._hot.move_to_end(lookup_key)
                    db_metrics.cache_result("ram_hit")
                    self._counts["ram_hits"] += 1
                    return seconds
                self._hot.pop(lookup_key, None)
            try:
                if self.path.is_file():
                    with closing(self._read_connect()) as db:
                        family, ambiguous = self._external_family(db, key, now) if external_alias else ((key,), False)
                        if ambiguous:
                            row = None
                        else:
                            placeholders = ",".join("?" for _ in family)
                            row = db.execute(
                                "SELECT identity, seconds, observed_at FROM estimates_v1 WHERE identity IN ("
                                + placeholders + ") AND schema=? AND provenance='provider' "
                                "ORDER BY CASE WHEN identity=? THEN 0 ELSE 1 END LIMIT 1",
                                (*family, SCHEMA, family[0])).fetchone()
                    if row and valid(row[1]) and 0 <= now - row[2] < TTL:
                        self._remember(row[0], row[1], row[2], now)
                        db_metrics.cache_result("disk_hit")
                        self._counts["disk_hits"] += 1
                        return float(row[1])
            except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
                self._quarantine_if_corrupt(exc)
                db_metrics.cache_result("error")
                self._counts["misses"] += 1
                return None
            db_metrics.cache_result("miss")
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
            except (sqlite3.Error, OSError, ValueError) as exc:
                self._quarantine_if_corrupt(exc)  # unavailable knowledge must never interrupt playback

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

    @staticmethod
    def _programme_key(query):
        if (isinstance(query, tuple) and len(query) == 4 and query[0] == "programme"
                and isinstance(query[1], str) and 1 <= len(query[1]) <= 200
                and all(ch.isprintable() and ch not in "/\\:@" for ch in query[1])
                and query[2:] == (0, 0)):
            return json.dumps(("programme", " ".join(query[1].casefold().split()), 0, 0),
                              ensure_ascii=True)
        return None

    def put_title(self, query, seconds):
        """Provider-validated bare titles are estimates, not byte identities."""
        self.put(identity_key(query=query) or self._programme_key(query), seconds)

    def title_duration(self, query):
        """Find previously harvested title evidence, without contacting a provider.

        Exact qualified titles are preferred. Bare names may match a single
        cached film release, but never guess an episode or select a remake.
        Existing databases need no backfill: JSON identity prefixes are indexed.
        """
        exact = identity_key(query=query)
        bare = self._programme_key(query)
        if exact is None and bare is None:
            return None
        if exact is not None:
            seconds = self.get(exact)
            if valid(seconds):
                return seconds
        if not self.path.is_file():
            return None
        now = self.clock()
        try:
            with closing(self._read_connect()) as db:
                tables = {row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
                candidates = set()
                file_estimates = set()
                releases = set()
                lookup_identity = bare or exact
                family, ambiguous = self._external_family(db, lookup_identity, now)
                if ambiguous:
                    return None
                family = tuple(dict.fromkeys((family[0], lookup_identity)))
                placeholders = ",".join("?" for _ in family)
                if bare:
                    name = json.loads(bare)[1]
                    prefix = json.dumps(("film", name), ensure_ascii=True)[:-1] + ", "
                    # Prefix interval over the existing identity primary keys.
                    low, high = prefix, prefix[:-1] + "!"
                    where = "(identity IN (" + placeholders + ") OR (identity>=? AND identity<?))"
                    args = (*family, low, high)
                else:
                    where, args = "identity IN (" + placeholders + ")", family
                estimates = db.execute(
                    "SELECT identity, seconds FROM estimates_v1 WHERE " + where
                    + " AND schema=? AND provenance='provider' AND observed_at>? AND observed_at<=? LIMIT 65",
                    (*args, SCHEMA, now - TTL, now)).fetchall() if "estimates_v1" in tables else []
                if len(estimates) > 64:
                    return None
                for key, seconds in estimates:
                    if valid(seconds):
                        candidates.add(float(seconds))
                        if bare and key != bare:
                            releases.add(key)
                if "receiver_facts_v1" in tables:
                    rows = db.execute(
                        "SELECT identity, facts FROM receiver_facts_v1 WHERE " + where
                        + " AND observed_at>? AND observed_at<=? LIMIT 65",
                        (*args, now - TTL, now)).fetchall()
                    if len(rows) > 64:
                        return None
                    for key, raw in rows:
                        facts = json.loads(raw)
                        if not isinstance(facts, dict):
                            continue
                        # A known release is ambiguity evidence even when its
                        # receiver never reported a usable runtime.
                        if bare and key != bare:
                            releases.add(key)
                        seconds = facts.get("duration")
                        if facts.get("stream_type") == "LIVE":
                            continue
                        if valid(seconds):
                            candidates.add(float(seconds))
                        elif exact is not None:
                            estimate = _finite_file_estimate(facts)
                            if estimate is not None:
                                file_estimates.add(estimate)
                if len(releases) > 1 or len(candidates) > 1:
                    return None
                if candidates:
                    return candidates.pop()
                # Never combine size and rate from separate observed variants.
                # A bare title cannot establish a file identity; only an exact
                # film/episode can reuse a consistent finite-file estimate.
                return file_estimates.pop() if len(file_estimates) == 1 else None
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return None

    def record_observation(self, identity, payload):
        """Keep distinct receiver-reported variants; never populate estimate authority."""
        if not isinstance(identity, str) or len(identity) > 2048 or not isinstance(payload, str) or len(payload) > 4096:
            return False
        try:
            now = self.clock()
            with closing(self._connect()) as db, db:
                family, ambiguous = self._external_family(db, identity, now)
                if ambiguous:
                    # Conflicting title aliases must not attach telemetry to either item.
                    return True
                identity = family[0]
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
            now = self.clock()
            with closing(self._read_connect()) as db:
                family, ambiguous = self._external_family(db, identity, now)
                if ambiguous:
                    return []
                placeholders = ",".join("?" for _ in family)
                rows = db.execute(
                    "SELECT facts, observed_at FROM receiver_facts_v1 WHERE identity IN (" + placeholders + ") "
                    "ORDER BY observed_at DESC LIMIT 512", family).fetchall()
            found = []
            seen = set()
            for raw, stamp in rows:
                if not 0 <= now - stamp < TTL or raw in seen:
                    continue
                seen.add(raw)
                facts = json.loads(raw)
                if isinstance(facts, dict):
                    found.append(facts)
                if len(found) == 8:
                    break
            return found
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return []

    def search_media(self, text, *, limit=20):
        """Search rich external metadata and return its safe indexed telemetry."""
        from external_metadata_cache import MetadataCache
        records = MetadataCache(self.path, clock=self.clock).search(text, limit=limit)
        for record in records:
            identity = record.get("identity_id")
            record["telemetry"] = {
                "runtime_seconds": self.get(identity) if isinstance(identity, str) else None,
                "receiver_observations": self.observations(identity) if isinstance(identity, str) else [],
            }
        return records
