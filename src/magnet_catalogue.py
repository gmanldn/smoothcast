"""Durable local public magnet observations; no network or playback authority."""
from __future__ import annotations

import base64
import re
import sqlite3
import time
import threading
import unicodedata
from contextlib import closing
from pathlib import Path

import error_log
import paths
import search_query
import task_runtime
from cache_privacy import ensure_private_directory

_PROVIDERS = frozenset(("archive", "archive_texts", "webtorrent"))
# Cached rows keep their reviewed origin name; historical rows never claim a swarm.
_CACHED_LABELS = {"archive": "Cached archive", "archive_texts": "Cached Internet Archive books",
                  "webtorrent": "Cached webtorrent"}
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


def _alternate_title_expression(terms: list[str]) -> str:
    """Bounded FTS alternatives, never raw query syntax or a relaxed OR of words."""
    if not terms:
        return ""
    variants = []
    if len(terms[-1]) >= 4 and terms[-1].isalpha():
        variants.append(" AND ".join(f'"{word}"' for word in terms[:-1] + [terms[-1]]) + "*")
    # One adjacent join (e.g. "star light" -> "starlight"), keeping every
    # other term. A phrase makes the variant more specific than loose tokens.
    for i, (left, right) in enumerate(zip(terms, terms[1:])):
        if left.isalpha() and right.isalpha() and min(len(left), len(right)) >= 2 and len(left + right) >= 6:
            words = terms[:i] + [left + right] + terms[i + 2:]
            variants.append('"' + " ".join(words) + '"')
            if len(variants) >= 7:
                break
    # A compact single title word may be two words in the publisher's title.
    if len(terms) == 1 and terms[0].isalpha() and 6 <= len(terms[0]) <= 14:
        word = terms[0]
        variants.extend('"' + word[:i] + " " + word[i:] + '"' for i in range(3, len(word) - 2))
    return " OR ".join("(" + variant + ")" for variant in dict.fromkeys(variants))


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
            archive_id = (archive_id if provider in ("archive", "archive_texts") and isinstance(archive_id, str)
                          and _ARCHIVE_ID.fullmatch(archive_id) else "")
            details.append((digest, provider, title, license_url, size, now, kind, archive_id))
        if not clean:
            return 0
        with closing(self._connect()) as db, db:
            # Build the existing index while empty, not after a large first import.
            if not db.execute("SELECT 1 FROM observations LIMIT 1").fetchone():
                try:
                    self._ensure_title_index(db, empty_only=True)
                except sqlite3.OperationalError as exc:
                    if "no such module: fts5" not in str(exc).casefold():
                        raise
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


    def search(self, query: object, *, providers=None, limit=8, on_cold_index=None) -> list[dict]:
        """Search retained public titles; historical metadata is not swarm evidence."""
        if not isinstance(query, str) or not 1 <= len(query) <= 200:
            return []
        terms = re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", query).casefold())[:12]
        fallback_terms = re.findall(r"[^\W_]+", search_query.normalise(query))[:12]
        allowed = tuple(sorted(_PROVIDERS if providers is None else _PROVIDERS.intersection(providers)))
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
            index_ready = False
            try:
                if on_cold_index is None:
                    self._ensure_title_index(db)
                    index_ready = True
                else:
                    index_ready = db.execute("SELECT 1 FROM sqlite_master WHERE name='title_index' AND type='table'").fetchone() is not None
                    if not index_ready:
                        on_cold_index()
                rows = (self._fts_rows(db, expression, allowed, limit, ranked=True)
                        if index_ready else self._like_rows(db, fallback_terms, allowed))
            except sqlite3.OperationalError as exc:
                message = str(exc).casefold()
                if "interrupted" in message:
                    # A cold index build may have rolled back: use the base table.
                    fallback_deadline = time.monotonic() + 0.05
                    db.set_progress_handler(lambda: int(time.monotonic() >= fallback_deadline), 1000)
                    try:
                        rows = (self._fts_rows(db, expression, allowed, limit, ranked=False)
                                if index_ready else self._like_rows(db, fallback_terms, allowed))
                    except sqlite3.OperationalError:
                        rows = []
                elif "fts5" in message:
                    rows = self._like_rows(db, fallback_terms, allowed)
                else:
                    raise
            # Exact hits always precede spelling/spacing alternatives. Do not
            # start optional work on a cold index or grant a second time budget.
            if index_ready and len({row["id"] for row in rows}) < limit and time.monotonic() < deadline:
                alternative = _alternate_title_expression(terms)
                if alternative:
                    try:
                        rows = [*rows, *self._fts_rows(db, alternative, allowed, limit, ranked=True)]
                    except sqlite3.OperationalError as exc:
                        if "interrupted" not in str(exc).casefold():
                            raise
                        # A slow optional search must never discard exact results.
            found = {}
            for row in rows:
                result = dict(row)
                kind = result.pop("kind", None)
                archive_id = result.pop("archive_id", None)
                result.update(source=_CACHED_LABELS.get(result["provider"], "Cached " + result["provider"]),
                              seeders=None, seed_provenance="unknown", kind=kind if kind in _KINDS else "unknown")
                if (result["provider"] in ("archive", "archive_texts") and isinstance(archive_id, str)
                        and _ARCHIVE_ID.fullmatch(archive_id)):
                    result["archive_id"] = archive_id
                found.setdefault(result["id"], result)
                if len(found) >= limit:
                    break
            return list(found.values())

    @staticmethod
    def _fts_rows(db, expression, allowed, limit, *, ranked):
        # Each infohash can occur once per enabled provider.
        placeholders = ", ".join("?" for _ in allowed)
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
                 AND k.provider IN (""" + placeholders + ") " + order + " LIMIT ?",
            (expression, *allowed, limit * len(allowed))).fetchall()

    @staticmethod
    def _like_rows(db, terms, allowed):
        """Bounded parameterised Unicode-aware fallback when SQLite lacks FTS5."""
        if not terms:
            return []
        db.create_function("fold_title", 1, search_query.normalise, deterministic=True)

        def escape(term):
            return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        placeholders = ", ".join("?" for _ in allowed)
        clauses = " AND ".join("fold_title(o.title) LIKE ? ESCAPE '\\'" for _ in terms)
        return db.execute(
            "SELECT lower(hex(o.infohash)) AS id, o.provider, o.title, o.license, o.size, o.last_seen, "
            "d.kind, d.archive_id FROM observations AS o "
            "LEFT JOIN observation_details AS d ON d.infohash=o.infohash AND d.provider=o.provider "
            "AND d.title=o.title AND d.license=o.license AND d.size=o.size AND d.last_seen=o.last_seen "
            "WHERE o.provider IN (" + placeholders + ") AND " + clauses +
            " ORDER BY o.last_seen DESC, id, o.provider LIMIT 1000",
            (*allowed, *("%" + escape(search_query.normalise(t)) + "%" for t in terms))).fetchall()

    @staticmethod
    def _ensure_title_index(db, *, empty_only=False):
        # Serialize initial migration across processes; DDL and backfill commit together.
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='title_index'").fetchone():
            return
        with db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='title_index'").fetchone():
                return
            if empty_only and db.execute("SELECT 1 FROM observations LIMIT 1").fetchone():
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
            count = catalogue.observe(provider, batch)
            return type(count) is int and 0 < count == len(batch)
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
        count = catalogue.observe(provider, rows)
        if type(count) is int and 0 < count == len(rows):
            return True
        error_log.log_throttled("magnet-catalogue-write", "Magnet catalogue persistence incomplete",
                                code="media.catalogue_write")
        return False
    except (OSError, sqlite3.Error):
        error_log.log_throttled("magnet-catalogue-write", "Magnet catalogue persistence unavailable",
                                code="media.catalogue_write")
        return False


def cached_results(text: str, policy: dict) -> list[dict]:
    """Advisory retained results; live provider policy remains authoritative."""
    import magnet_index_migration
    providers = tuple(name for name in _PROVIDERS if policy.get(name) is True)
    try:
        catalogue = Catalogue(paths.state_dir() / "magnet-catalogue" / "catalogue.sqlite", timeout=0.15)
        return catalogue.search(text, providers=providers, limit=policy["result_limit"],
                                on_cold_index=lambda: magnet_index_migration.schedule(catalogue._connect, task_runtime.shared()))
    except (sqlite3.Error, OSError):
        error_log.log_throttled("magnet-catalogue-read", "Magnet catalogue retrieval unavailable",
                                code="media.catalogue_read")
        return []


def has_observation(provider: str, digest: str, *, max_age: float | None = None,
                    now: float | None = None) -> bool | None:
    """Exact durable publisher receipt; None means storage could not be checked.

    With ``max_age``, an expired or future-dated receipt is False, so the bounded
    catalogue worker revalidates it; the last-good row stays until that succeeds.
    """
    if provider not in _PROVIDERS or identity(digest) is None:
        return None
    try:
        catalogue = Catalogue(paths.state_dir() / "magnet-catalogue" / "catalogue.sqlite",
                              timeout=0.15)
        seen = [row["last_seen"] for row in catalogue.lookup(digest) if row["provider"] == provider]
    except (OSError, sqlite3.Error):
        return None
    if max_age is None:
        return bool(seen)
    now = time.time() if now is None else now
    return any(type(value) is int and 0 <= now - value <= max_age for value in seen)
