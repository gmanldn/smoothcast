"""Pure guess of what a Find query is: show, film, music, book or unknown (#8070).

No I/O. Metadata knowledge arrives through an injected ``lookup(name)`` that
returns ``external_identify.candidates``-shaped dicts (``kind``: series, film,
episode, music; ``title``); callers pass a cache-backed or reviewed-source
lookup, tests pass a fake. Explicit hints in the query win, a user override
beats everything, and anything unclear stays ``unknown``.
"""
from __future__ import annotations

import re

from find_schema import MEDIA_KINDS, UNKNOWN_KIND, normalise_kind
import external_identify
import find_seasons

_BOOK = re.compile(r"(?<![a-z0-9])(epub|mobi|azw3?|pdf|ebook|audiobook|paperback|novel)(?![a-z0-9])", re.I)
_MUSIC = re.compile(r"(?<![a-z0-9])(album|discography|flac|mp3|ost|soundtrack|lossless|ep|single)(?![a-z0-9])", re.I)
_FILM = re.compile(r"(?<![a-z0-9])(bluray|brrip|bdrip|webrip|dvdrip|remux|hdrip)(?![a-z0-9])", re.I)
_KIND_OF_CANDIDATE = {"series": "show", "episode": "show", "programme": "show",
                      "film": "film", "music": "music", "book": "book"}
MIN_LOOKUP_SCORE = 0.9


def _result(kind: str, confidence: float, reason: str) -> dict:
    return {"kind": kind, "confidence": round(confidence, 2), "reason": reason}


def classify(query: object, lookup=None, override: object = None) -> dict:
    """``{"kind", "confidence", "reason"}``; kind is one of MEDIA_KINDS or ``unknown``."""
    chosen = normalise_kind(override)
    if chosen in MEDIA_KINDS:
        return _result(chosen, 1.0, "user override")
    if not isinstance(query, str) or not query.strip() or len(query) > 200:
        return _result(UNKNOWN_KIND, 0.0, "empty query")
    release = find_seasons.parse_release(query)
    if release.season is not None or release.episode is not None or release.pack:
        return _result("show", 0.95, "season or episode marker in query")
    if _BOOK.search(query):
        return _result("book", 0.9, "book format word in query")
    if _MUSIC.search(query):
        return _result("music", 0.85, "music word in query")
    if _FILM.search(query):
        return _result("film", 0.8, "film release word in query")
    parsed = external_identify.parse(query)
    if parsed is None:
        return _result(UNKNOWN_KIND, 0.0, "nothing to identify")
    name, year, _season, _episode = parsed
    if callable(lookup):
        try:
            found = lookup(name)
        except (OSError, ValueError, TypeError, KeyError, TimeoutError):
            found = None
        wanted = external_identify._normal(name)
        kinds = {_KIND_OF_CANDIDATE.get(c.get("kind"))
                 for c in (found if isinstance(found, list) else [])
                 if isinstance(c, dict) and external_identify._normal(c.get("title")) == wanted}
        kinds.discard(None)
        if len(kinds) == 1:
            kind = kinds.pop()
            return _result(kind, 0.85, "exact title match in metadata lookup")
        if len(kinds) > 1:
            return _result(UNKNOWN_KIND, 0.3, "title matches more than one kind")
    if year is not None:
        return _result("film", 0.6, "title with a year")
    return _result(UNKNOWN_KIND, 0.0, "no signal")
