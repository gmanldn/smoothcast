"""Room-local confirmed catalogue matches, never a playback or source clock authority."""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import json
import math
import re
import threading
from pathlib import Path

import external_identify
from external_art_policy import canonical_external_art

LIMIT = 128
MAX_BYTES = 256 * 1024


def alias(text):
    """Hash only bounded, explicit, non-URL title queries (no tab or receiver IDs)."""
    if (not isinstance(text, str) or any(c in text for c in "/\\@")
            or re.search(r"(?i)www\.|\w+=\S+|\S{32,}|:(?!\s)", text)):
        return None
    parsed = external_identify.parse(text)
    if parsed is None:
        return None
    name, year, season, episode = parsed
    normalized = (external_identify._normal(name), year, season, episode)
    return hashlib.sha256(json.dumps(normalized, ensure_ascii=True).encode()).hexdigest()


def _qualified_text(query):
    if not isinstance(query, tuple) or len(query) != 4:
        return None
    kind, name, first, second = query
    from media_identity import identity_key
    if identity_key(query=query) is None:
        return None
    return f"{name} {first}" if kind == "film" else f"{name} S{first:02d}E{second:02d}"


def _record(row):
    """Store only catalogue facts and a validated public catalogue identity."""
    if not isinstance(row, dict):
        return None
    kind, title, year = row.get("kind"), row.get("title"), row.get("year")
    if (kind not in {"film", "episode", "series"} or not isinstance(title, str)
            or not 1 <= len(title) <= 160 or any(not c.isprintable() or c in "/\\@" for c in title)
            or not alias(title)):
        return None
    if type(year) is not int or not 1920 <= year <= 2049:
        year = None
    runtime = row.get("runtime")
    if type(runtime) not in (int, float) or not math.isfinite(runtime) or not 0 < runtime <= 7 * 86400:
        runtime = None
    provider = row.get("provider")
    provider = provider if isinstance(provider, str) and provider in {"Apple", "TVmaze", "Wikidata"} else None
    provider_id = row.get("provider_id")
    provider_id = provider_id if type(provider_id) is int and 0 < provider_id <= 2**53 - 1 else None
    imdb_id = row.get("imdb_id")
    imdb_id = imdb_id if isinstance(imdb_id, str) and re.fullmatch(r"tt[0-9]{7,10}", imdb_id) else None
    season, episode = row.get("season"), row.get("episode")
    season = season if type(season) is int and 0 <= season <= 99 else None
    episode = episode if type(episode) is int and 1 <= episode <= 999 else None
    record = {"kind": kind, "title": title, "year": year, "runtime": runtime,
              "provider": provider, "provider_id": provider_id,
              "imdb_id": imdb_id, "season": season, "episode": episode,
              "artwork": canonical_external_art(row.get("artwork"))}
    identity = external_identify.canonical_identity(record)
    if not identity:
        return None
    from playback_state import external_title_query
    query = external_title_query({"title": f"{title} ({year})" if kind == "film" and year else title})
    if kind == "film" and (not query or query[0] != "film"):
        return None
    if kind == "episode":
        # Keep the provider's explicit series premiere year if present.
        original = row.get("query")
        if (not isinstance(original, (tuple, list)) or len(original) != 4
                or original[0] != "episode" or not isinstance(original[1], str)
                or not query or query[0] != "episode" or tuple(original[2:]) != query[2:]
                or original[1].split(" (", 1)[0] != query[1].split(" (", 1)[0]):
            return None
        from media_identity import identity_key
        query = tuple(original)
        if identity_key(query=query) is None:
            return None
    record["query"] = query if kind != "series" else None
    record["label"] = external_identify.label(record)
    return record


class ConfirmedMatches:
    """Bounded, private room aliases; optional durable storage, never owner-thread I/O."""

    def __init__(self, path=None):
        self.path = Path(path) if path is not None else None
        self.lock = threading.RLock()
        self.epoch = 0
        self._rows = OrderedDict()
        self._loaded = False
        self._active = None

    def _load(self):
        if self._loaded:
            return
        self._loaded = True
        if self.path is None:
            return
        try:
            if self.path.is_symlink() or self.path.stat().st_size > MAX_BYTES:
                return
            with self.path.open("rb") as source:
                data = json.loads(source.read(MAX_BYTES + 1))
            if isinstance(data, dict):
                for key, value in list(data.items())[-LIMIT:]:
                    if isinstance(key, str) and re.fullmatch(r"[0-9a-f]{64}", key):
                        row = _record(value)
                        if row:
                            self._rows[key] = row
        except (OSError, ValueError, TypeError, RecursionError):
            return

    def _save(self):
        if self.path is None:
            return
        try:
            from cache_privacy import write_private_json_atomic
            write_private_json_atomic(self.path, dict(self._rows))
        except OSError:
            # The in-memory room remains usable if its disk is unavailable.
            return

    def generation(self):
        with self.lock:
            return self.epoch

    def find(self, text):
        key = alias(text)
        with self.lock:
            self._load()
            row = self._rows.get(key)
            return dict(row) if row else None

    def find_qualified(self, query):
        """Only an independently year/episode-qualified source can auto-reuse a choice."""
        with self.lock:
            row = self.find(_qualified_text(query))
            return (row, self.epoch) if row and row.get("query") == query else (None, self.epoch)

    def remember(self, text, candidate, session, epoch):
        key, row = alias(text), _record(candidate)
        if key is None or row is None:
            return False
        with self.lock:
            if epoch != self.epoch:
                return False
            self._load()
            keys = {key}
            qualified = alias(_qualified_text(row["query"]))
            if qualified:
                keys.add(qualified)
            for item in sorted(keys):
                self._rows[item] = row
                self._rows.move_to_end(item)
            self._active = (session, keys)
            while len(self._rows) > LIMIT:
                self._rows.popitem(last=False)
            self._save()
            return True

    def forget(self, session):
        with self.lock:
            if self._active is None or self._active[0] != session:
                return
            for key in self._active[1]:
                self._rows.pop(key, None)
            self._active = None
            self._save()

    def reset(self):
        with self.lock:
            # Never publish a new room while an old room's durable matches remain.
            # Unlink is atomic and also works when the cache was never created.
            if self.path is not None:
                self.path.unlink(missing_ok=True)
            self.epoch += 1
            self._loaded = True
            self._rows.clear()
            self._active = None
