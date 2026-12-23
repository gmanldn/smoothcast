"""Durable local public magnet observations; no network or playback authority."""
from __future__ import annotations

import base64
import math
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
# sqlite3.SQLITE_* constants exist only on Python 3.11+; fall back to the stable C codes.
_TRANSIENT_CODES = (getattr(sqlite3, "SQLITE_BUSY", 5), getattr(sqlite3, "SQLITE_LOCKED", 6))
_KINDS = frozenset(("book", "film", "music", "show"))
_ARCHIVE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}\Z")
_SEARCH_DEADLINE = 0.25  # seconds a ranked search may run before partial rows are returned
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

    def __init__(self, path: Path, *, clock=time.time, timeout=2.0):
        self.path = path
        self.clock = clock
        self.timeout = timeout

    def _connect(self):
        ensure_private_directory(self.path.parent)
        if self.path.is_symlink():
            raise OSError("Catalogue path must not be a symlink")
        db = sqlite3.connect(self.path, timeout=self.timeout)
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS observations (
                infohash BLOB NOT NULL, provider TEXT NOT NULL,
                title TEXT NOT NULL, license TEXT NOT NULL, size INTEGER NOT NULL,
                first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL,
                PRIMARY KEY (infohash, provider)) WITHOUT ROWID""")
            # Additive table: older builds can still write the original seven columns.
            db.execute("""CREATE TABLE IF NOT EXISTS observation_details (
                infohash BLOB NOT NULL, provider TEXT NOT NULL,
                title TEXT NOT NULL, license TEXT NOT NULL, size INTEGER NOT NULL,
                last_seen INTEGER NOT NULL, kind TEXT NOT NULL, archive_id TEXT NOT NULL,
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
        details = []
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
            kind, archive_id = row.get("kind"), row.get("archive_id")
            kind = kind if isinstance(kind, str) and kind in _KINDS else "unknown"
            archive_id = (archive_id if provider == "archive" and isinstance(archive_id, str)
                          and _ARCHIVE_ID.fullmatch(archive_id) else "")
            details.append((digest, provider, title, license_url, size, now, kind, archive_id))
        if not clean:
            return 0
        with closing(self._connect()) as db, db:
            db.executemany("""INSERT INTO observations VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(infohash, provider) DO UPDATE SET
                    title = CASE WHEN (excluded.last_seen, excluded.title, excluded.license, excluded.size) >=
                                     (last_seen, title, license, size) THEN excluded.title ELSE title END,
                    license = CASE WHEN (excluded.last_seen, excluded.title, excluded.license, excluded.size) >=
                                     (last_seen, title, license, size) THEN excluded.license ELSE license END,
                    size = CASE WHEN (excluded.last_seen, excluded.title, excluded.license, excluded.size) >=
                                     (last_seen, title, license, size) THEN excluded.size ELSE size END,
                    first_seen = min(first_seen, excluded.first_seen),
                    last_seen = max(last_seen, excluded.last_seen)""", clean)
            # Use the same core winner as observations; deterministic tie-break for
            # additive fields. A downgraded writer cannot attach stale details to
            # changed core metadata because reads also match the core version.
            db.executemany("""INSERT INTO observation_details VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(infohash, provider) DO UPDATE SET
                    title=excluded.title, license=excluded.license, size=excluded.size,
                    last_seen=excluded.last_seen, kind=excluded.kind, archive_id=excluded.archive_id
                WHERE (excluded.last_seen, excluded.title, excluded.license, excluded.size,
                       excluded.kind != 'unknown', excluded.kind, excluded.archive_id) >
                      (last_seen, title, license, size, kind != 'unknown', kind, archive_id)""", details)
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


    def search(self, query: object, *, providers=("archive", "webtorrent"), limit=8) -> list[dict]:
        """Search retained public titles; historical metadata is not swarm evidence."""
        if not isinstance(query, str) or not 1 <= len(query) <= 200:
            return []
        terms = re.findall(r"[^\W_]+", query.casefold())[:12]
        allowed = tuple(sorted(_PROVIDERS.intersection(providers)))
        if not terms or not allowed or type(limit) is not int or not 1 <= limit <= 100:
            return []
        if not self.path.exists():
            return []
        expression = " AND ".join('"' + term + '"' for term in terms)
        with closing(self._connect()) as db:
            db.execute("PRAGMA busy_timeout=250")
            deadline = time.monotonic() + _SEARCH_DEADLINE
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            db.row_factory = sqlite3.Row
            try:
                self._ensure_title_index(db)
                rows = self._fts_rows(db, expression, allowed, limit, ranked=True)
            except sqlite3.OperationalError as exc:
                message = str(exc).casefold()
                if "interrupted" in message:
                    # Deadline hit on a broad query: return cheap unranked partial rows.
                    db.set_progress_handler(None, 0)
                    try:
                        rows = self._fts_rows(db, expression, allowed, limit, ranked=False)
                    except sqlite3.OperationalError:
                        rows = []
                elif "fts5" in message:
                    rows = self._like_rows(db, terms, allowed)
                else:
                    raise
            found = {}
            for row in rows:
                result = dict(row)
                kind = result.pop("kind", None)
                archive_id = result.pop("archive_id", None)
                result.update(source="Cached " + result["provider"], seeders=None,
                              seed_provenance="unknown", kind=kind if kind in _KINDS else "unknown")
                if (result["provider"] == "archive" and isinstance(archive_id, str)
                        and _ARCHIVE_ID.fullmatch(archive_id)):
                    result["archive_id"] = archive_id
                found.setdefault(result["id"], result)
                if len(found) >= limit:
                    break
            return list(found.values())

    @staticmethod
    def _fts_rows(db, expression, allowed, limit, *, ranked):
        # A title may be held by both providers, so allow two rows per wanted result.
        order = "ORDER BY rank, o.last_seen DESC, id, o.provider" if ranked else ""
        return db.execute(
            """SELECT lower(hex(o.infohash)) AS id, o.provider, o.title,
                      o.license, o.size, o.last_seen, d.kind, d.archive_id
               FROM title_index
               JOIN title_keys AS k ON k.rowid = title_index.rowid
               JOIN observations AS o ON o.infohash = k.infohash AND o.provider = k.provider
               LEFT JOIN observation_details AS d ON d.infohash=o.infohash AND d.provider=o.provider
                   AND d.title=o.title AND d.license=o.license AND d.size=o.size AND d.last_seen=o.last_seen
               WHERE title_index MATCH ?
                 AND k.provider IN (?, ?) """ + order + " LIMIT ?",
            (expression, allowed[0], allowed[-1], limit * 2)).fetchall()

    @staticmethod
    def _like_rows(db, terms, allowed):
        """Bounded parameterised fallback when SQLite lacks FTS5."""
        def escape(term):
            return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        clauses = " AND ".join("lower(o.title) LIKE ? ESCAPE '\\'" for _ in terms)
        return db.execute(
            "SELECT lower(hex(o.infohash)) AS id, o.provider, o.title, o.license, o.size, o.last_seen, "
            "d.kind, d.archive_id FROM observations AS o "
            "LEFT JOIN observation_details AS d ON d.infohash=o.infohash AND d.provider=o.provider "
            "AND d.title=o.title AND d.license=o.license AND d.size=o.size AND d.last_seen=o.last_seen "
            "WHERE o.provider IN (?, ?) AND " + clauses +
            " ORDER BY o.last_seen DESC, id, o.provider LIMIT 1000",
            (allowed[0], allowed[-1], *("%" + escape(t) + "%" for t in terms))).fetchall()

    @staticmethod
    def _ensure_title_index(db):
        # Serialize initial migration across processes; DDL and backfill commit together.
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='title_index'").fetchone():
            return
        with db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='title_index'").fetchone():
                return
            db.execute("""CREATE TABLE title_keys (
                rowid INTEGER PRIMARY KEY, infohash BLOB NOT NULL, provider TEXT NOT NULL,
                UNIQUE(infohash, provider))""")
            db.execute("CREATE VIRTUAL TABLE title_index USING fts5(title)")
            db.execute("INSERT INTO title_keys(infohash, provider) SELECT infohash, provider FROM observations")
            db.execute("""INSERT INTO title_index(rowid, title)
                SELECT k.rowid, o.title FROM title_keys AS k JOIN observations AS o
                ON o.infohash=k.infohash AND o.provider=k.provider""")
            db.execute("""CREATE TRIGGER title_index_insert AFTER INSERT ON observations BEGIN
                INSERT INTO title_keys(infohash, provider) VALUES (new.infohash, new.provider);
                INSERT INTO title_index(rowid, title)
                SELECT rowid, new.title FROM title_keys WHERE infohash=new.infohash AND provider=new.provider;
                END""")
            db.execute("""CREATE TRIGGER title_index_delete AFTER DELETE ON observations BEGIN
                DELETE FROM title_index WHERE rowid IN
                    (SELECT rowid FROM title_keys WHERE infohash=old.infohash AND provider=old.provider);
                DELETE FROM title_keys WHERE infohash=old.infohash AND provider=old.provider;
                END""")
            db.execute("""CREATE TRIGGER title_index_update AFTER UPDATE ON observations
                WHEN old.title != new.title BEGIN
                UPDATE title_index SET title=new.title WHERE rowid IN
                    (SELECT rowid FROM title_keys WHERE infohash=new.infohash AND provider=new.provider);
                END""")


def _write_with_retry(catalogue, provider, batch, scope) -> bool:
    """Retry lock contention only, with a fixed budget and cooperative shutdown."""
    for delay in (0.05, 0.2, 0.5, None):
        if scope is not None and scope.cancelled:
            return False
        try:
            catalogue.observe(provider, batch)
            return True
        except sqlite3.OperationalError as exc:
            code = getattr(exc, "sqlite_errorcode", 0) or 0
            if (code & 0xff) not in _TRANSIENT_CODES:
                return False
            if delay is None:
                return False
            if scope is None:
                time.sleep(delay)
            elif scope.wait(delay):
                return False
        except (OSError, sqlite3.Error):
            return False
    return False


_WRITE_SLOTS = threading.BoundedSemaphore(8)


def enqueue_observations(provider: str, rows) -> bool:
    """Schedule public observations independently of the search cancellation scope."""
    if provider not in _PROVIDERS or not rows:
        return False
    batch = tuple({key: row.get(key) for key in ("id", "title", "license", "size", "kind", "archive_id")}
                  for row in rows if isinstance(row, dict))
    if not batch:
        return False

    def report():
        error_log.log_throttled("magnet-catalogue-write", "Magnet catalogue persistence unavailable",
                                code="media.catalogue_write")

    if not _WRITE_SLOTS.acquire(blocking=False):
        report()
        return False

    observed_at = time.time()

    def write(scope):
        catalogue = Catalogue(paths.state_dir() / "magnet-catalogue" / "catalogue.sqlite",
                              clock=lambda: observed_at)
        return _write_with_retry(catalogue, provider, batch, scope)

    def settled(future):
        _WRITE_SLOTS.release()
        if future.cancelled() or future.exception() is not None or future.result() is not True:
            report()

    try:
        runtime = task_runtime.shared()
        future = runtime.submit("disk", runtime.scope(deadline=30.0), write)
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


def commit_observations(provider: str, rows) -> bool:
    """Commit on the discovery worker before returning success, not on the UI thread.

    Bound SQLite lock waits; a failed commit is not an acknowledgement. Live
    discovery remains available even if catalogue persistence is unavailable.
    """
    if provider not in _PROVIDERS or not rows:
        return False
    try:
        catalogue = Catalogue(paths.state_dir() / "magnet-catalogue" / "catalogue.sqlite",
                              timeout=0.15)
        if catalogue.observe(provider, rows):
            return True
        return False
    except (OSError, sqlite3.Error):
        error_log.log_throttled("magnet-catalogue-write", "Magnet catalogue persistence unavailable",
                                code="media.catalogue_write")
        return False


def cached_results(text: str, policy: dict) -> list[dict]:
    """Advisory retained results; live provider policy remains authoritative."""
    providers = tuple(name for name in _PROVIDERS if policy.get(name) is True)
    try:
        return Catalogue(paths.state_dir() / "magnet-catalogue" / "catalogue.sqlite").search(
            text, providers=providers, limit=policy["result_limit"])
    except (sqlite3.Error, OSError):
        error_log.log_throttled("magnet-catalogue-read", "Magnet catalogue retrieval unavailable",
                                code="media.catalogue_read")
        return []


def has_fresh_observation(provider: str, digest: str, *, max_age: float,
                          now: float | None = None) -> bool | None:
    """Whether a reviewed publisher receipt is fresh enough to skip revalidation.

    A missing, expired, future-dated or malformed receipt returns False so the
    bounded catalogue worker can refresh it. None means storage or clock
    evidence could not be read; callers must not treat that as permission to
    replace the last-good row.
    """
    if (provider not in _PROVIDERS or identity(digest) is None
            or type(max_age) not in (int, float) or max_age < 0):
        return None
    observed_now = time.time() if now is None else now
    if type(observed_now) not in (int, float) or not math.isfinite(observed_now):
        return None
    try:
        catalogue = Catalogue(paths.state_dir() / "magnet-catalogue" / "catalogue.sqlite",
                              timeout=0.15)
        rows = catalogue.lookup(digest)
        row = next((item for item in rows if item.get("provider") == provider), None)
        if row is None:
            return False
        last_seen = row.get("last_seen")
        if type(last_seen) is not int:
            return False
        age = observed_now - last_seen
        return 0 <= age <= max_age
    except (OSError, sqlite3.Error):
        return None


def has_observation(provider: str, digest: str) -> bool | None:
    """Exact durable publisher receipt; None means storage could not be checked."""
    if provider not in _PROVIDERS or identity(digest) is None:
        return None
    try:
        catalogue = Catalogue(paths.state_dir() / "magnet-catalogue" / "catalogue.sqlite",
                              timeout=0.15)
        return any(row["provider"] == provider for row in catalogue.lookup(digest))
    except (OSError, sqlite3.Error):
        return None
