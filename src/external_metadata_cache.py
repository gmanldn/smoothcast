"""Durable, identity-keyed external media metadata and search index."""
from __future__ import annotations

from contextlib import closing
import json
import math
from pathlib import Path
import re
import sqlite3
import threading
import time

import cache_privacy
import external_metadata_merge as merge
import lookup_reason
import sqlite_busy
from media_identity import identity_key, programme_key
from external_identify import MIN_IDENTITY_CONFIDENCE, canonical_identity

TTL = 30 * 86400
LIMIT = 10_000
MAX_PAYLOAD = 4096
# Bounded internal timestamps are additional to the public payload budget.
MAX_STORED_PAYLOAD = MAX_PAYLOAD + 512
_PROVIDERS = frozenset({"Apple", "TVmaze", "Wikidata"})
_PROVENANCE_FIELDS = frozenset({"title", "year", "runtime", "description", "genres", "imdb_id",
                               "artist", "album", "artwork"})
_MATCH_BASES = frozenset({"exact_title_year_unique", "exact_series_episode_unique",
                          "exact_title_unique_provider_id", "exact_title_artist_album",
                          "exact_title_artist_unique_track", "direct_provider_record"})


def _identity(query):
    if (isinstance(query, tuple) and len(query) == 4 and query[0] == "music"
            and all(isinstance(value, str) and 1 <= len(value) <= 120
                    and all(ch.isprintable() and ch not in "/\\:@" for ch in value)
                    for value in query[1:3])
            and (query[3] == "" or (isinstance(query[3], str) and len(query[3]) <= 120
                 and all(ch.isprintable() and ch not in "/\\:@" for ch in query[3])))):
        return json.dumps(("music", *(" ".join(value.casefold().split()) for value in query[1:])),
                          ensure_ascii=True)
    return identity_key(query=query) or programme_key(query)


# Any scheme://, www. host or query-string-bearing word may carry a private URL or token.
# Also bare host/path words, e-mail addresses, opaque schemes, key=value pairs and long opaque tokens.
_URL_LIKE = re.compile(
    r"(?i)\b[a-z][a-z0-9+.-]*://\S*|\bwww\.\S+|\S*\w\?\w+=\S*|(?<!\S)//\S+"
    r"|(?<!\S)(?:mailto|data|javascript|vbscript|blob|magnet|tel|sms):\S*"
    r"|\S+@\S+|(?<!\S)[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}/\S*|(?<!\S)\w+=\S+|\S{32,}")


def _text(value, maximum):
    if not isinstance(value, str) or len(value) > maximum:
        return None
    text = " ".join(value.split())
    if not text or any(not ch.isprintable() for ch in text):
        return None
    return text


def clean_record(value):
    """Keep bounded display facts backed by one stable, high-confidence identity."""
    kind = value.get("kind") if isinstance(value, dict) else None
    if not isinstance(kind, str) or kind not in {"film", "series", "episode", "music"}:
        return None
    title = _text(value.get("title"), 160)
    if title is None or any(ch in "/\\@" for ch in title):
        return None
    year = value.get("year")
    if type(year) is not int or not 1920 <= year <= 2049:
        year = None
    runtime = value.get("runtime")
    if type(runtime) not in (int, float) or not 0 < runtime <= 7 * 86400:
        runtime = None
    description = _text(value.get("description"), 500)
    if description is not None:
        description = " ".join(_URL_LIKE.sub("", description).split())[:500] or None
    genres = value.get("genres")
    if not isinstance(genres, list):
        genres = []
    genres = [text for item in genres[:3] if (text := _text(item, 40))
              and not any(ch in "/\\@" for ch in text)]
    raw_provider = value.get("provider")
    provider = raw_provider if isinstance(raw_provider, str) and raw_provider in _PROVIDERS else None
    provider_id = value.get("provider_id")
    if type(provider_id) is not int or not 0 < provider_id <= 2**53 - 1:
        provider_id = None
    collection_id = value.get("collection_id")
    if type(collection_id) is not int or not 0 < collection_id <= 2**53 - 1:
        collection_id = None
    artist = _text(value.get("artist"), 120)
    if artist is not None and any(ch in "/\\@" for ch in artist):
        artist = None
    album = _text(value.get("album"), 120)
    if album is not None and any(ch in "/\\@" for ch in album):
        album = None
    imdb_id = value.get("imdb_id")
    if not isinstance(imdb_id, str) or not re.fullmatch(r"tt[0-9]{7,10}", imdb_id):
        imdb_id = None
    try:
        from external_art_policy import canonical_external_art
        artwork = canonical_external_art(value.get("artwork"))
    except (ImportError, ValueError):
        artwork = None
    season, episode = value.get("season"), value.get("episode")
    if (kind != "episode" or type(season) is not int or not 0 <= season <= 99
            or type(episode) is not int or not 1 <= episode <= 999):
        season = episode = None
    confidence = value.get("confidence")
    if type(confidence) not in (int, float) or not MIN_IDENTITY_CONFIDENCE <= confidence <= 1.0:
        return None
    match_basis = value.get("match_basis")
    if not isinstance(match_basis, str) or match_basis not in _MATCH_BASES:
        return None
    identity_source = {"provider": provider, "kind": kind, "provider_id": provider_id,
                       "imdb_id": imdb_id, "season": season, "episode": episode}
    identity_id = canonical_identity(identity_source)
    if (identity_id is None or (value.get("identity_id") is not None
                                and value.get("identity_id") != identity_id)):
        return None
    provenance = value.get("provenance")
    provenance = provenance if isinstance(provenance, dict) else {}
    clean_provenance = {field: source for field, source in provenance.items()
                        if isinstance(field, str) and field in _PROVENANCE_FIELDS
                        and isinstance(source, str) and source in _PROVIDERS}
    if provider and not clean_provenance:
        clean_provenance = {field: provider for field, fact in (
            ("title", title), ("year", year), ("runtime", runtime),
            ("description", description), ("genres", genres), ("artist", artist),
            ("album", album), ("artwork", artwork)) if fact not in (None, [], "")}
    record = {"identity_id": identity_id, "confidence": float(confidence), "match_basis": match_basis,
              "kind": kind, "title": title, "year": year,
              "runtime": float(runtime) if runtime is not None else None,
              "description": description, "genres": genres, "provider": provider,
              "provider_id": provider_id, "collection_id": collection_id,
              "artist": artist, "album": album, "imdb_id": imdb_id, "artwork": artwork,
              "season": season, "episode": episode, "provenance": clean_provenance}
    try:
        encoded = json.dumps(record, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return None
    return record if len(encoded.encode("utf-8")) <= MAX_PAYLOAD else None


_FLIGHT_LIMIT = 64
_FLIGHT_WAIT = 2.0
_FLIGHT_POLL = 0.05
_flight_lock = threading.Lock()
_flights: dict[tuple[str, str], threading.Event] = {}
_SPARSE_RECHECK = 900.0  # seconds; no per-status-poll catalogue retry
_sparse_retry: dict[tuple[str, str], float] = {}  # bounded under _flight_lock


def _wait_for_catalogue_flight(event, cancelled):
    """Wait only on a background worker, without retaining the registry lock."""
    deadline = time.monotonic() + _FLIGHT_WAIT
    while not cancelled():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        if event.wait(min(_FLIGHT_POLL, remaining)):
            return not cancelled()
    return False


def _sparse_film_due(record, cache):
    return (isinstance(cache, MetadataCache) and record is not None
            and record.get("kind") == "film"
            and (not merge.own_fact(record, "description") or not merge.own_fact(record, "genres"))
            and cache.clock() - record["observed_at"] >= _SPARSE_RECHECK)


def _supplement_film(previous, rich):
    """Only supplement missing work facts across corroborated Apple/Wikidata IDs."""
    if (previous is None or previous["identity_id"] == rich["identity_id"]
            or previous["kind"] != "film" or rich["kind"] != "film"
            or {previous["provider"], rich["provider"]} != {"Apple", "Wikidata"}
            or not previous["imdb_id"] or previous["imdb_id"] != rich["imdb_id"]
            or not previous["year"] or previous["year"] != rich["year"]
            or merge.search_text(previous["title"]) != merge.search_text(rich["title"])
            or rich["match_basis"] == "direct_provider_record"):
        return rich
    # Retain the alias and its exact provider identity. A catalogue runtime
    # may describe another cut, so never transfer it across provider IDs.
    record = dict(rich)
    for key in ("identity_id", "provider", "provider_id", "title", "match_basis"):
        record[key] = previous[key]
    record["confidence"] = min(previous["confidence"], rich["confidence"])
    record["provenance"] = {key: value for key, value in previous["provenance"].items()
                            if key in {"title", "year", "imdb_id"}}
    for key in merge.TIMED_FIELDS:
        if key not in {"description", "genres", "artwork"} or merge.own_fact(previous, key):
            record[key] = [] if key == "genres" else None
        elif record[key]:
            record["provenance"][key] = rich["provenance"].get(key, rich["provider"])
    return clean_record(record)


def _read_or_lookup_catalogue(query, cache, lookup, cancelled, previous):
    if cancelled():
        return None
    try:
        rich = clean_record(lookup(query, cancelled))
    except (OSError, ValueError, TimeoutError):
        lookup_reason.note(lookup_reason.PROVIDER_FAILED)
        rich = None
    if cancelled():
        return None
    incoming = rich
    if rich is not None:
        rich = _supplement_film(previous, rich)
    if rich is not None:
        if cache is not None and cache.put(query, rich):
            # An ambiguous alias is intentionally unresolved; do not bypass it.
            rich = cache.get(query)
        elif rich is not incoming:
            rich = previous  # failed supplemental write must not discard verified facts
        return None if cancelled() else rich
    if previous is not None:
        return {key: value for key, value in previous.items() if key != "refresh_required"}
    return None


def resolve_public_catalogue(query, *, cache, lookup, cancelled, network):
    """Shared cache-first resolution for public catalogue facts, on a worker.

    A successful write returns the cumulative durable projection. Concurrent
    authorised callers for the same database and query share one provider
    attempt, then independently reread SQLite. No session data is shared.
    """
    if query is None or cancelled():
        return None
    previous = cache.get(query) if cache is not None else None
    if cancelled():
        return None
    sparse = _sparse_film_due(previous, cache)
    if previous is not None and not previous.get("refresh_required") and not sparse:
        return previous
    if not network:
        return ({key: value for key, value in previous.items() if key != "refresh_required"}
                if previous is not None else None)
    if not isinstance(cache, MetadataCache):
        return _read_or_lookup_catalogue(query, cache, lookup, cancelled, previous)
    alias = _identity(query)
    if alias is None:
        return None
    try:
        flight_key = (str(cache.path.resolve()), alias)
    except (OSError, RuntimeError):
        return None
    with _flight_lock:
        event = _flights.get(flight_key)
        if event is None:
            if sparse and _sparse_retry.get(flight_key, 0) > time.monotonic():
                return previous
            if len(_flights) >= _FLIGHT_LIMIT:
                return previous if sparse else None
            event = threading.Event()
            _flights[flight_key] = event
            leader = True
        else:
            leader = False
    if not leader:
        if not _wait_for_catalogue_flight(event, cancelled):
            return previous if sparse and not cancelled() else None
        rich = cache.get(query)
        return None if cancelled() else rich
    try:
        # A writer may have completed between the initial miss and admission.
        previous = cache.get(query)
        if cancelled():
            return None
        sparse = _sparse_film_due(previous, cache)
        if previous is not None and not previous.get("refresh_required") and not sparse:
            return previous
        return _read_or_lookup_catalogue(query, cache, lookup, cancelled, previous)
    finally:
        with _flight_lock:
            if sparse and not cancelled():
                if flight_key not in _sparse_retry and len(_sparse_retry) >= _FLIGHT_LIMIT:
                    del _sparse_retry[min(_sparse_retry, key=_sparse_retry.get)]
                _sparse_retry[flight_key] = time.monotonic() + _SPARSE_RECHECK
            _flights.pop(flight_key, None)
            event.set()


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS external_metadata_v2 (
        identity_id TEXT PRIMARY KEY, metadata TEXT NOT NULL, title_key TEXT NOT NULL,
        provider TEXT NOT NULL, provider_id TEXT NOT NULL, kind TEXT NOT NULL,
        year INTEGER, confidence REAL NOT NULL, metadata_revision INTEGER NOT NULL DEFAULT 2,
        observed_at REAL NOT NULL, expires_at REAL NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS external_metadata_title ON external_metadata_v2(title_key, expires_at)")
    db.execute("CREATE INDEX IF NOT EXISTS external_metadata_provider ON external_metadata_v2(provider, provider_id, expires_at)")
    db.execute("CREATE INDEX IF NOT EXISTS external_metadata_age ON external_metadata_v2(observed_at, identity_id)")
    db.execute("""CREATE TABLE IF NOT EXISTS external_metadata_aliases_v1 (
        alias TEXT PRIMARY KEY, identity_id TEXT NOT NULL, confidence REAL NOT NULL,
        match_basis TEXT NOT NULL, observed_at REAL NOT NULL, expires_at REAL NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS external_alias_target ON external_metadata_aliases_v1(identity_id, expires_at)")
    db.execute("CREATE INDEX IF NOT EXISTS external_alias_age ON external_metadata_aliases_v1(observed_at, alias)")
    db.execute("""CREATE TABLE IF NOT EXISTS external_metadata_alias_conflicts_v1 (
        alias TEXT PRIMARY KEY, observed_at REAL NOT NULL, expires_at REAL NOT NULL)""")
    try:
        db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS external_metadata_fts USING fts5(
            identity_id UNINDEXED, title, artist, album, description, genres,
            provider, provider_id, imdb_id, tokenize='unicode61 remove_diacritics 2')""")
    except sqlite3.OperationalError:
        # SQLite builds without FTS5 retain the indexed exact/prefix lookup path.
        pass


def _has_fts(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='external_metadata_fts'").fetchone() is not None


def _index(db, record):
    if _has_fts(db):
        db.execute("DELETE FROM external_metadata_fts WHERE identity_id=?", (record["identity_id"],))
        db.execute("""INSERT INTO external_metadata_fts
            (identity_id, title, artist, album, description, genres, provider, provider_id, imdb_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                   (record["identity_id"], record["title"], record["artist"] or "",
                    record["album"] or "", record["description"] or "",
                    " ".join(record["genres"]), record["provider"] or "",
                    str(record["provider_id"] or ""), record["imdb_id"] or ""))


def _with_times(raw, observed_at, expires_at, metadata_revision=2, *, now, expected_identity=None):
    """Project only live fields; legacy rows use their original row timestamp."""
    try:
        payload = json.loads(raw)
        record = clean_record(payload)
    except (ValueError, TypeError, RecursionError):
        # A damaged stored row is a cache miss, not a failure of the caller.
        return None
    if record is None or (expected_identity is not None and record['identity_id'] != expected_identity):
        return None
    stamps = payload.get("field_observed_at")
    ranks = payload.get("field_confidence")
    legacy = "field_observed_at" not in payload
    legacy_ranks = "field_confidence" not in payload
    mesh = payload.get("mesh_fields")
    mesh = mesh if isinstance(mesh, dict) else {}
    live_times, live_ranks, expired = {}, {}, []
    for key in merge.TIMED_FIELDS:
        if record[key] in (None, [], ""):
            continue
        stamp = observed_at if legacy else stamps.get(key) if isinstance(stamps, dict) else None
        rank = record["confidence"] if legacy_ranks else ranks.get(key) if isinstance(ranks, dict) else None
        if (type(stamp) in (int, float) and observed_at - TTL < stamp < expires_at
                and 0 <= now - stamp < TTL and type(rank) in (int, float)
                and MIN_IDENTITY_CONFIDENCE <= rank <= 1.0
                and (key not in mesh or (type(mesh[key]) is int and now < mesh[key]))):
            live_times[key] = float(stamp)
            live_ranks[key] = float(rank)
            continue
        record[key] = [] if key == "genres" else None
        record["provenance"].pop(key, None)
        expired.append(key)
    record["field_observed_at"] = live_times
    record["field_confidence"] = live_ranks
    if live_mesh := {key: mesh[key] for key in live_times if key in mesh}:
        record["mesh_fields"] = live_mesh
    record["observed_at"] = float(observed_at)
    record["expires_at"] = float(expires_at)
    if expired:
        record["expired_fields"] = expired
    if metadata_revision < 2 or expired:
        record["refresh_required"] = True
    return record


class MetadataCache:
    """Cache-first metadata store, searchable by provider identity or any rich field.

    All SQLite and network access belongs to the existing metadata worker. The
    authoritative SQLite snapshot prevents stale instance-local metadata projections.
    """
    def __init__(self, path, *, clock=time.time):
        self.path, self.clock = Path(path), clock

    def _read(self, sql, args):
        if not self.path.is_file() or self.path.is_symlink():
            return None
        try:
            with closing(sqlite_busy.connect_bounded(
                    self.path.absolute().as_uri() + "?mode=ro", "interactive", uri=True)) as db:
                return db.execute(sql, args).fetchone()
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return None

    def get(self, query):
        alias = _identity(query)
        if alias is None or self.path.is_symlink():
            return None
        now = self.clock()
        # Resolve conflicts, the alias and its target in one SQLite snapshot.
        # A conflict or an expired target must not trigger legacy promotion.
        row = self._read("""SELECT a.identity_id, m.metadata, m.observed_at,
                m.expires_at, m.metadata_revision
            FROM external_metadata_aliases_v1 a
            LEFT JOIN external_metadata_v2 m ON m.identity_id=a.identity_id AND m.expires_at>?
            WHERE a.alias=? AND a.expires_at>? AND NOT EXISTS (
                SELECT 1 FROM external_metadata_alias_conflicts_v1 c
                WHERE c.alias=a.alias AND c.expires_at>?)
            UNION ALL SELECT NULL, NULL, NULL, NULL, NULL
            FROM external_metadata_alias_conflicts_v1 WHERE alias=? AND expires_at>?
            LIMIT 1""", (now, alias, now, now, alias, now))
        if row is None:
            legacy = self._read("SELECT metadata, observed_at FROM external_metadata_v1 WHERE identity=?",
                                (alias,))
            if legacy is None or not 0 <= now - legacy[1] < TTL:
                return None
            upgraded = self._upgrade_legacy(query, legacy[0])
            if upgraded is None:
                return None
            expires_at = legacy[1] + TTL
            if not self.put(query, upgraded, observed_at=legacy[1], metadata_revision=1):
                upgraded["observed_at"], upgraded["expires_at"] = legacy[1], expires_at
                upgraded["refresh_required"] = True
                return upgraded
            return self.get_identity(upgraded["identity_id"])
        if row[1] is None:
            lookup_reason.note(lookup_reason.AMBIGUOUS)  # two works have answered to this title
        return _with_times(*row[1:], now=now, expected_identity=row[0]) if row[1] is not None else None

    @staticmethod
    def _upgrade_legacy(query, raw):
        """Promote a v1 positive only when its original exact query still agrees."""
        try:
            record = json.loads(raw)
        except (ValueError, TypeError, RecursionError):
            return None
        if not isinstance(record, dict) or not isinstance(query, tuple) or len(query) != 4:
            return None
        kind, name, first, second = query
        row_kind = record.get("kind")
        basis = None
        record["artwork"] = None  # v1 discarded provider artwork; refresh it once
        if kind == "music" and row_kind == "music":
            if (merge.search_text(record.get("title")) != merge.search_text(name)
                    or merge.search_text(record.get("artist")) != merge.search_text(first)
                    or (second and merge.search_text(record.get("album")) != merge.search_text(second))):
                return None
            basis = "exact_title_artist_album" if second else "exact_title_artist_unique_track"
            record["confidence"] = 0.99
        elif kind == "film" and row_kind == "film":
            if (merge.search_text(record.get("title")) != merge.search_text(name)
                    or record.get("year") != first):
                return None
            basis, record["confidence"] = "exact_title_year_unique", 0.99
        elif kind == "episode" and row_kind == "episode":
            match = re.fullmatch(r"(.+?)\s+S(\d{1,2})E(\d{1,3})", record.get("title", ""), re.I)
            series = re.sub(r"\s+\(\d{4}\)$", "", name) if isinstance(name, str) else ""
            if (not match or merge.search_text(match[1]) != merge.search_text(series)
                    or int(match[2]) != first or int(match[3]) != second):
                return None
            record["season"], record["episode"] = first, second
            basis, record["confidence"] = "exact_series_episode_unique", 0.99
        elif kind == "programme" and row_kind in {"film", "series"}:
            if merge.search_text(record.get("title")) != merge.search_text(name):
                return None
            basis = ("exact_title_year_unique" if record.get("year") is not None
                     else "exact_title_unique_provider_id")
            record["confidence"] = 0.99 if record.get("year") is not None else 0.93
        else:
            return None
        record["match_basis"] = basis
        record["identity_id"] = canonical_identity(record)
        return clean_record(record)

    def get_identity(self, identity_id):
        if not isinstance(identity_id, str) or len(identity_id) > 96 or self.path.is_symlink():
            return None
        now = self.clock()
        row = self._read("SELECT metadata, observed_at, expires_at, metadata_revision FROM external_metadata_v2 "
                         "WHERE identity_id=? AND expires_at>?", (identity_id, now))
        if row is None:
            return None
        return _with_times(*row, now=now, expected_identity=identity_id)

    def incomplete(self, after="", *, scan=200, limit=8):
        """Identities lacking shareable facts, with the identity to continue after ("" at the end).

        Ordered by public identity, so the sequence says nothing about recency or use.
        """
        found, last, now = [], "", self.clock()
        if not self.path.is_file() or self.path.is_symlink():
            return found, last
        try:
            with closing(sqlite_busy.connect_bounded(
                    self.path.absolute().as_uri() + "?mode=ro", "interactive", uri=True)) as db:
                rows = db.execute("SELECT identity_id, metadata, observed_at, expires_at, metadata_revision "
                                  "FROM external_metadata_v2 WHERE identity_id>? AND expires_at>? "
                                  "ORDER BY identity_id LIMIT ?", (after, now, scan)).fetchall()
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return found, last
        for row in rows:
            last = row[0]
            record = _with_times(*row[1:], now=now, expected_identity=last)
            missing = merge.missing_fields(record) if record else ()
            if missing:
                found.append((last, missing))
                if len(found) == limit:
                    return found, last
        return found, last if len(rows) == scan else ""

    def fill_from_peer(self, identity_id, fields):
        """Store already validated peer facts in the gaps of a known record.

        The row's own age, expiry and title aliases do not move.
        """
        if self.path.is_symlink() or not self.path.is_file():
            return False
        now = self.clock()
        try:
            with closing(sqlite_busy.connect_bounded(self.path, "interactive")) as db, db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT metadata, observed_at, expires_at, metadata_revision "
                                 "FROM external_metadata_v2 WHERE identity_id=? AND expires_at>?",
                                 (identity_id, now)).fetchone()
                previous = _with_times(*row, now=now, expected_identity=identity_id) if row else None
                record = merge.fill_gaps(previous, fields, clean_record) if previous else None
                if record is None:
                    return False
                encoded = json.dumps(record, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
                if len(encoded.encode("utf-8")) > MAX_STORED_PAYLOAD:
                    return False
                db.execute("UPDATE external_metadata_v2 SET metadata=? WHERE identity_id=?",
                           (encoded, identity_id))
                _index(db, record)
            return True
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return False

    def search(self, text, *, limit=20):
        """Search title, people, album, description, genres and public provider IDs."""
        query = merge.search_text(text)
        if not query or not self.path.is_file() or self.path.is_symlink():
            return []
        limit = max(1, min(100, limit if type(limit) is int else 20))
        # Limit returned records, not unvalidated index candidates. Keep the
        # extra work bounded even if the index contains many expired facts.
        candidate_limit = max(64, 4 * limit)
        now = self.clock()
        tokens = query.split()[:8]
        match = " AND ".join(f'"{token}"*' for token in tokens)
        try:
            with closing(sqlite_busy.connect_bounded(
                    self.path.absolute().as_uri() + "?mode=ro", "interactive", uri=True)) as db:
                rows = []
                fts = _has_fts(db)
                if fts:
                    rows = db.execute("""SELECT m.identity_id, m.metadata, m.observed_at, m.expires_at, m.metadata_revision
                        FROM external_metadata_fts f JOIN external_metadata_v2 m USING(identity_id)
                        WHERE external_metadata_fts MATCH ? AND m.expires_at>?
                        ORDER BY m.confidence DESC, m.observed_at DESC, m.identity_id LIMIT ?""",
                                      (match, now, candidate_limit)).fetchall()
                else:
                    prefix = tokens[0]
                    rows = db.execute("""SELECT identity_id, metadata, observed_at, expires_at, metadata_revision
                        FROM external_metadata_v2 WHERE title_key>=? AND title_key<? AND expires_at>?
                        ORDER BY confidence DESC, observed_at DESC, identity_id LIMIT ?""",
                                      (prefix, prefix + "\uffff", now, candidate_limit)).fetchall()
            found = []
            for row in rows:
                record = _with_times(*row[1:], now=now, expected_identity=row[0])
                if record is None:
                    continue
                if (not fts or record.get("expired_fields")) and not merge.visible_search_match(record, tokens):
                    continue
                found.append(record)
                if len(found) >= limit:
                    break
            return found
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return []

    def put(self, query, value, *, observed_at=None, metadata_revision=2):
        alias = _identity(query)
        if alias is None:
            return False
        return self._put(alias, value, observed_at=observed_at, metadata_revision=metadata_revision)

    def put_identity(self, value):
        """Persist a validated public provider record without asserting a title alias."""
        return self._put(None, value)

    def _put(self, alias, value, *, observed_at=None, metadata_revision=2):
        record = clean_record(value)
        if record is None or self.path.is_symlink():
            return False
        if alias is not None and record["match_basis"] == "direct_provider_record":
            return False
        identity_id = record["identity_id"]
        clock_now = self.clock()
        now = clock_now if observed_at is None else observed_at
        if (type(now) not in (int, float) or not math.isfinite(now)
                or not 0 <= clock_now - now < TTL
                or type(metadata_revision) is not int or metadata_revision not in {1, 2}):
            return False
        expires_at = now + TTL
        record = merge.seed_field_evidence(record, now)
        advance_identity = True
        try:
            cache_privacy.ensure_private_directory(self.path.parent)
            with closing(sqlite_busy.connect_bounded(self.path, "interactive")) as db, db:
                # Serialize read/merge/write across independent cache instances.
                db.execute("BEGIN IMMEDIATE")
                _schema(db)
                db.execute("DELETE FROM external_metadata_v2 WHERE identity_id=? AND expires_at<=?",
                           (identity_id, clock_now))
                previous_row = db.execute(
                    "SELECT metadata, observed_at, expires_at, metadata_revision "
                    "FROM external_metadata_v2 WHERE identity_id=?", (identity_id,)).fetchone()
                if previous_row and previous_row[3] == metadata_revision:
                    previous = _with_times(*previous_row, now=clock_now, expected_identity=identity_id)
                    if previous is not None:
                        advance_identity = (now >= previous_row[1]
                                            and record["confidence"] >= previous["confidence"]
                                            and (alias is not None
                                                 or previous["match_basis"] == "direct_provider_record"))
                        merged = merge.merge_sparse_record(previous, record, clean_record,
                                                     advance_identity=advance_identity)
                        if merged is None:
                            return True
                        record = merged
                        if not advance_identity:
                            # Supplemental evidence cannot extend the identity's TTL or alias.
                            now, expires_at = previous_row[1], previous_row[2]
                encoded = json.dumps(record, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
                if len(encoded.encode("utf-8")) > MAX_STORED_PAYLOAD:
                    return False
                db.execute("""INSERT INTO external_metadata_v2
                    (identity_id, metadata, title_key, provider, provider_id, kind, year,
                     confidence, metadata_revision, observed_at, expires_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(identity_id) DO UPDATE SET metadata=excluded.metadata,
                    title_key=excluded.title_key, provider=excluded.provider,
                    provider_id=excluded.provider_id, kind=excluded.kind, year=excluded.year,
                    confidence=excluded.confidence, metadata_revision=excluded.metadata_revision,
                    observed_at=excluded.observed_at,
                    expires_at=excluded.expires_at
                    WHERE external_metadata_v2.metadata_revision<excluded.metadata_revision
                    OR (external_metadata_v2.metadata_revision=excluded.metadata_revision
                        AND external_metadata_v2.observed_at<=excluded.observed_at
                        AND external_metadata_v2.confidence<=excluded.confidence)""",
                           (identity_id, encoded, merge.search_text(record["title"]), record["provider"],
                            str(record["provider_id"] or record["imdb_id"] or ""), record["kind"],
                            record["year"], record["confidence"], metadata_revision, now, expires_at))
                stored_row = db.execute("SELECT metadata, observed_at, expires_at, metadata_revision "
                                        "FROM external_metadata_v2 WHERE identity_id=?", (identity_id,)).fetchone()
                stored_record = (_with_times(*stored_row, now=clock_now, expected_identity=identity_id)
                                 if stored_row else None)
                if stored_record is None:
                    return False
                if advance_identity and alias is not None:
                    conflict = db.execute("SELECT expires_at FROM external_metadata_alias_conflicts_v1 "
                                          "WHERE alias=?", (alias,)).fetchone()
                    if conflict and conflict[0] <= now:
                        db.execute("DELETE FROM external_metadata_alias_conflicts_v1 WHERE alias=?", (alias,))
                        conflict = None
                    existing = db.execute("SELECT identity_id FROM external_metadata_aliases_v1 "
                                          "WHERE alias=? AND expires_at>?", (alias, now)).fetchone()
                    if existing and existing[0] != identity_id:
                        db.execute("DELETE FROM external_metadata_aliases_v1 WHERE alias=?", (alias,))
                        db.execute("""INSERT INTO external_metadata_alias_conflicts_v1 VALUES (?, ?, ?)
                            ON CONFLICT(alias) DO UPDATE SET observed_at=excluded.observed_at,
                            expires_at=excluded.expires_at""", (alias, now, expires_at))
                        conflict = (expires_at,)
                    if not conflict:
                        db.execute("""INSERT INTO external_metadata_aliases_v1
                            VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(alias) DO UPDATE SET
                            identity_id=excluded.identity_id, confidence=excluded.confidence,
                            match_basis=excluded.match_basis, observed_at=excluded.observed_at,
                            expires_at=excluded.expires_at""",
                                   (alias, identity_id, record["confidence"], record["match_basis"], now, expires_at))
                _index(db, stored_record)
                db.execute("DELETE FROM external_metadata_aliases_v1 WHERE expires_at<=?", (now,))
                db.execute("DELETE FROM external_metadata_alias_conflicts_v1 WHERE expires_at<=?", (now,))
                db.execute("DELETE FROM external_metadata_v2 WHERE expires_at<=?", (now,))
                db.execute("""DELETE FROM external_metadata_v2 WHERE identity_id IN (
                    SELECT identity_id FROM external_metadata_v2 ORDER BY observed_at DESC, identity_id DESC
                    LIMIT -1 OFFSET ?)""", (LIMIT,))
                db.execute("""DELETE FROM external_metadata_aliases_v1 WHERE identity_id NOT IN
                    (SELECT identity_id FROM external_metadata_v2)""")
                if _has_fts(db):
                    db.execute("""DELETE FROM external_metadata_fts WHERE identity_id NOT IN
                        (SELECT identity_id FROM external_metadata_v2)""")
            return True
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return False
