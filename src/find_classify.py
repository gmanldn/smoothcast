"""Pure guess of what a Find query is: show, film, music, book or unknown (#8070).

No I/O. Metadata knowledge arrives through an injected ``lookup(name)`` that
returns ``external_identify.candidates``-shaped dicts (``kind``: series, film,
episode, music; ``title``); callers pass a cache-backed or reviewed-source
lookup, tests pass a fake. Explicit hints in the query win, a user override
beats everything, and anything unclear stays ``unknown``.
"""
from __future__ import annotations

import re
import time

from external_art_policy import canonical_external_art
from find_query import listed_once, release_mark, title_relevance_rank, work_order
from find_schema import MEDIA_KINDS, UNKNOWN_KIND, normalise_kind
import external_identify
import find_seasons

_BOOK = re.compile(r"(?<![a-z0-9])(epub|mobi|azw3?|pdf|ebook|audiobook|paperback|novel)(?![a-z0-9])", re.I)
_MUSIC = re.compile(r"(?<![a-z0-9])(album|discography|flac|mp3|ost|soundtrack|lossless|ep|single)(?![a-z0-9])", re.I)
_FILM = re.compile(r"(?<![a-z0-9])(bluray|brrip|bdrip|webrip|dvdrip|remux|hdrip)(?![a-z0-9])", re.I)
_KIND_OF_CANDIDATE = {"series": "show", "episode": "show", "programme": "show",
                      "film": "film", "music": "music", "book": "book", "audiobook": "book"}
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


def classify_with_identity(query, lookup=None, override=None):
    """One classification lookup, with separate conservative work metadata.

    A title match identifies a catalogue work, not a torrent payload. Multiple
    editions may establish the media kind but not a unique year or runtime.
    """
    matched = []

    def observe(name):
        found = lookup(name)
        wanted = external_identify._normal(name)
        if isinstance(found, list):
            matched.extend(row for row in found if isinstance(row, dict)
                           and external_identify._normal(row.get("title")) == wanted)
        return found

    classification = classify(query, observe if callable(lookup) else None, override)
    kind = classification["kind"]
    records = [row for row in matched if _KIND_OF_CANDIDATE.get(row.get("kind")) == kind
               and isinstance(row.get("title"), str) and 0 < len(row["title"]) <= 200
               and row["title"].isprintable()]
    if kind not in MEDIA_KINDS or not records:
        return classification, None
    title = min(row["title"] for row in records)
    work = {"title": title, "kind": kind}
    years = {row["year"] if type(row.get("year")) is int and 1800 <= row["year"] <= 2199
             else None for row in records}
    if len(years) == 1 and None not in years:
        work["year"] = next(iter(years))
    # Only publish a runtime when the edition year is unambiguous.
    runtimes = {row["runtime"] if type(row.get("runtime")) in (int, float)
                and 0 < row["runtime"] <= 7 * 86400 else None for row in records}
    if "year" in work and len(runtimes) == 1 and None not in runtimes:
        work["runtime"] = next(iter(runtimes))
    return classification, work


# These are work metadata limits, independent of the acquisition result cap.
MAX_WORKS_PER_KIND = 20
MAX_WORK_CANDIDATES = 100


def _work_text(value, limit=200):
    return value.strip() if (isinstance(value, str) and 0 < len(value) <= limit
                             and value.isprintable() and value.strip()) else None


def _catalogue_identity(row):
    """Use reviewed provider IDs, never a caller-supplied identity string."""
    if row.get("ambiguous"):
        return None
    kind, provider = row.get("kind"), row.get("provider")
    if ((provider == "Apple" and kind in ("film", "music", "book", "audiobook"))
            or (provider == "TVmaze" and kind in ("series", "episode"))):
        # Episode identity must include coordinates, not a series IMDb ID.
        identity = external_identify.canonical_identity(row)
        if identity and (identity.startswith("apple:") or identity.startswith("tvmaze:")):
            return identity
    return None


def matching_works(name, candidates, *, this_year=None):
    """Project reviewed title candidates, without making any availability claim.

    Direct title and whole-phrase matches are evidence of relevance, not
    franchise membership. Distinct editions and musical artists stay distinct.
    Only typed catalogue records enter this projection; never infer a work
    identity from an acquisition filename or seed count.
    """
    import find_editions  # with the first lookup, not at startup
    wanted = external_identify._normal(name)
    if not wanted or not isinstance(candidates, list):
        return []
    unique = {}
    identified_signatures = set()
    anonymous = {}
    for row in candidates[:MAX_WORK_CANDIDATES]:
        if not isinstance(row, dict) or not isinstance(row.get("kind"), str):
            continue
        kind = _KIND_OF_CANDIDATE.get(row["kind"])
        title = _work_text(row.get("title"))
        if kind not in MEDIA_KINDS or title is None:
            continue
        actual = external_identify._normal(title)
        relevant = f" {wanted} " in f" {actual} " or (
            kind in ("film", "show") and title_relevance_rank(name, title) > 0)
        rank = 2 if wanted == actual else int(relevant)
        if not rank and row.get("query_match") is not True:
            continue
        year = row.get("year")
        year = year if type(year) is int and 1800 <= year <= 2199 else None
        artist = _work_text(row.get("artist")) if kind == "music" else None
        author = _work_text(row.get("author")) if kind == "book" else None
        signature = (kind, row["kind"], actual, year, external_identify._normal(artist or author))
        work = {"kind": kind, "title": title, "match_rank": rank}
        if year is not None:
            work["year"] = year
        work.update(release_mark(row, year, this_year))
        if (row.get("wikidata_id") and "unreleased" not in work
                and year == (this_year or time.gmtime().tm_year)):
            work["wikidata_id"] = row["wikidata_id"]  # only a film dated this year needs its exact date
        if artist:
            work["artist"] = artist
        if author:
            work["author"] = author
        if kind == "book":
            work.update(find_editions.projected(row, external_identify.catalogue_page))
        if kind == "film" and row.get("provider") == "Wikidata" and row.get("query_match") is True:
            person = _work_text(row.get("matched_person"), 160)
            if person:
                work["matched_person"] = person
        art = canonical_external_art(row.get("artwork"))
        if art:
            work["art_url"] = art  # host-only: the portal swaps it for a receipt
        identity = _catalogue_identity(row)
        if identity:
            work["identity_id"] = identity
            if row["kind"] == "episode":
                work["season"], work["episode"] = row["season"], row["episode"]
            page = external_identify.catalogue_page(identity, row.get("catalogue_url"))
            if page:
                work["catalogue_url"] = page
            previous = unique.setdefault(identity, work)
            if page and "catalogue_url" not in previous:
                previous["catalogue_url"] = page
            if art:
                previous.setdefault("art_url", art)
            identified_signatures.add(signature)
        else:
            anonymous.setdefault(signature, work)
    # An anonymous observation may repeat a known work's display facts.
    # It must never replace a provider identity or merge distinct IDs.
    for signature, work in anonymous.items():
        if signature not in identified_signatures:
            unique[signature] = work
    output = []
    for kind in ("film", "show", "music", "book"):
        ordered = sorted((work for work in unique.values() if work["kind"] == kind),
                         key=work_order(candidates[:MAX_WORK_CANDIDATES], name))
        output.extend(listed_once(ordered)[:MAX_WORKS_PER_KIND])
    return output


def classify_with_works(query, lookup=None, override=None, *, coverage=None, vetted=()):
    """One bounded metadata lookup; legacy classifier plus independent works.

    ``vetted`` holds reviewed-catalogue ``kind``/``title`` matches from discovery.
    An exact title may settle a query with no other signal, never one that is
    overridden or ambiguous.
    """
    candidates = []
    attempted = False

    def observe(name):
        nonlocal candidates, attempted
        if not attempted:
            attempted = True
            try:
                rows = lookup(name)
                observed = getattr(rows, "coverage", None)
                if coverage is not None and isinstance(observed, dict):
                    coverage.update({key: value for key, value in observed.items()
                                     if key in MEDIA_KINDS and value in (
                                         "searched", "partial", "unavailable", "not_searched")})
                candidates = [row for row in rows[:MAX_WORK_CANDIDATES]
                              if isinstance(row, dict) and isinstance(row.get("kind"), str)
                              ] if isinstance(rows, list) else []
            except (OSError, ValueError, TypeError, KeyError, TimeoutError):
                candidates = []
        return candidates

    classification, work = classify_with_identity(
        query, observe if callable(lookup) else None, override)
    parsed = external_identify.parse(query)
    if parsed is None:
        return classification, work, []
    name = parsed[0]
    if classification["reason"] == "no signal":
        wanted = external_identify._normal(name)
        kinds = {row.get("kind") for row in vetted
                 if external_identify._normal(row.get("title")) == wanted}
        if len(kinds) == 1 and kinds <= set(MEDIA_KINDS):
            classification = _result(kinds.pop(), 0.85, "exact title match in reviewed catalogue")
    # A shortcut or manual kind override must still list the other categories.
    if callable(lookup) and not attempted:
        observe(name)
    return classification, work, matching_works(name, candidates)
