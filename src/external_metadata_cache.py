"""Private durable cache for exact, sanitized external catalogue records."""
from __future__ import annotations

from contextlib import closing
import json
import math
import re
import sqlite3
import time

import cache_privacy

TTL = 30 * 86400
LIMIT = 10_000
MAX_PAYLOAD = 4096
_PROVIDERS = frozenset({"Apple", "TVmaze", "Wikidata"})
_PROVENANCE_FIELDS = frozenset({"title", "year", "runtime", "description", "genres", "imdb_id",
                               "artist", "album"})


def _identity(query):
    from media_knowledge import MediaKnowledge, identity_key

    if (isinstance(query, tuple) and len(query) == 4 and query[0] == "music"
            and all(isinstance(value, str) and 1 <= len(value) <= 120
                    and all(ch.isprintable() and ch not in "/\\:@" for ch in value)
                    for value in query[1:3])
            and (query[3] == "" or (isinstance(query[3], str) and len(query[3]) <= 120
                 and all(ch.isprintable() and ch not in "/\\:@" for ch in query[3])))):
        return json.dumps(("music", *(" ".join(value.casefold().split()) for value in query[1:])),
                          ensure_ascii=True)
    return identity_key(query=query) or MediaKnowledge._programme_key(query)


def _text(value, maximum):
    if not isinstance(value, str) or len(value) > maximum:
        return None
    text = " ".join(value.split())
    if not text or any(not ch.isprintable() for ch in text):
        return None
    return text


def clean_record(value):
    """Keep only bounded display facts, provenance names and public catalogue IDs."""
    kind = value.get("kind") if isinstance(value, dict) else None
    if not isinstance(value, dict) or kind not in {"film", "series", "episode", "music"}:
        return None
    title = _text(value.get("title"), 160)
    if title is None or any(ch in "/\\@" for ch in title):
        return None
    year = value.get("year")
    if type(year) is not int or not 1920 <= year <= 2049:
        year = None
    runtime = value.get("runtime")
    if (type(runtime) not in (int, float) or not math.isfinite(runtime)
            or not 0 < runtime <= 7 * 86400):
        runtime = None
    description = _text(value.get("description"), 500)
    if description is not None:
        description = re.sub(r"(?i)https?://\S+", "", description).strip()[:500] or None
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
    provenance = value.get("provenance")
    provenance = provenance if isinstance(provenance, dict) else {}
    clean_provenance = {field: source for field, source in provenance.items()
                        if isinstance(field, str) and field in _PROVENANCE_FIELDS
                        and isinstance(source, str) and source in _PROVIDERS}
    if provider and not clean_provenance:
        clean_provenance = {field: provider for field, fact in (
            ("title", title), ("year", year), ("runtime", runtime),
            ("description", description), ("genres", genres), ("artist", artist),
            ("album", album)) if fact not in (None, [], "")}
    record = {"kind": kind, "title": title, "year": year,
              "runtime": float(runtime) if runtime is not None else None,
              "description": description, "genres": genres, "provider": provider,
              "provider_id": provider_id, "collection_id": collection_id,
              "artist": artist, "album": album, "imdb_id": imdb_id,
              "provenance": clean_provenance}
    try:
        encoded = json.dumps(record, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return None
    return record if len(encoded.encode("utf-8")) <= MAX_PAYLOAD else None


class MetadataCache:
    """SQLite cache accessed only from the existing metadata worker."""
    def __init__(self, path, *, clock=time.time):
        self.path, self.clock = path, clock

    def get(self, query):
        identity = _identity(query)
        if identity is None or not self.path.is_file() or self.path.is_symlink():
            return None
        try:
            with closing(sqlite3.connect(self.path.absolute().as_uri() + "?mode=ro",
                                         uri=True, timeout=0.15)) as db:
                row = db.execute("SELECT metadata, observed_at FROM external_metadata_v1 "
                                 "WHERE identity=?", (identity,)).fetchone()
            if row is None or not 0 <= self.clock() - row[1] < TTL:
                return None
            record = clean_record(json.loads(row[0]))
            return record
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return None

    def put(self, query, value):
        identity = _identity(query)
        record = clean_record(value)
        if identity is None or record is None or self.path.is_symlink():
            return False
        try:
            cache_privacy.ensure_private_directory(self.path.parent)
            now = self.clock()
            encoded = json.dumps(record, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
            with closing(sqlite3.connect(self.path, timeout=0.15)) as db, db:
                db.execute("""CREATE TABLE IF NOT EXISTS external_metadata_v1 (
                    identity TEXT PRIMARY KEY, metadata TEXT NOT NULL, observed_at REAL NOT NULL)""")
                db.execute("CREATE INDEX IF NOT EXISTS external_metadata_age "
                           "ON external_metadata_v1(observed_at, identity)")
                db.execute("""INSERT INTO external_metadata_v1 VALUES (?, ?, ?)
                    ON CONFLICT(identity) DO UPDATE SET metadata=excluded.metadata,
                    observed_at=excluded.observed_at""", (identity, encoded, now))
                db.execute("DELETE FROM external_metadata_v1 WHERE observed_at < ?", (now - TTL,))
                db.execute("""DELETE FROM external_metadata_v1 WHERE identity IN (
                    SELECT identity FROM external_metadata_v1 ORDER BY observed_at DESC, identity DESC
                    LIMIT -1 OFFSET ?)""", (LIMIT,))
            return True
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return False
