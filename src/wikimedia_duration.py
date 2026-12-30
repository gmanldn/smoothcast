"""Bounded, exact-title/year film runtime lookup via Wikimedia's Wikidata API.

No receiver URLs, HTML scraping, fuzzy first-result guessing or extra dependencies.
Only the injected qualified HTTPS fetcher performs I/O. Runtime is an estimate.
"""
from __future__ import annotations

import hashlib
import math
import re
import threading
import time
from concurrent.futures import wait
from urllib.parse import quote, unquote, urlencode, urlsplit

import find_film_wikidata

_API = "https://www.wikidata.org/w/api.php?"
_FILM_TYPES = {"Q11424", "Q24869", "Q24862"}
_UNIT_SECONDS = {"Q7727": 60, "Q11574": 1, "Q25235": 3600}
_MAX_CANDIDATES = 5
_DATES_BUDGET = 2.0  # how long a search waits for exact release dates
_DATES_TTL, _DATES_FAULT_TTL, _DATES_MAX = 3600.0, 60.0, 256


def _norm(value):
    return " ".join(re.findall(r"[^\W_]+", value.casefold())) if isinstance(value, str) else ""


def _url(**params):
    return _API + urlencode({"format": "json", **params})


def _values(claims, prop):
    rows = claims.get(prop, [])
    if not isinstance(rows, list):
        return
    for row in rows:
        if not isinstance(row, dict) or row.get("rank") == "deprecated":
            continue
        snak = row.get("mainsnak")
        if not isinstance(snak, dict) or snak.get("snaktype") != "value":
            continue
        data = snak.get("datavalue")
        if isinstance(data, dict) and isinstance(data.get("value"), dict):
            yield data["value"]


def _year(value):
    timestamp = value.get("time")
    if not isinstance(timestamp, str) or type(value.get("precision")) is not int or value["precision"] < 9:
        return None
    match = re.match(r"^\+(\d{4})-", timestamp)
    return int(match[1]) if match else None


def _today():
    return time.strftime("%Y-%m-%d", time.gmtime())


def film_due(claims, today):
    """Whether every release date is still to come (#10295); one too vague to place is no evidence."""
    dates = list(_values(claims, "P577"))
    for value in dates:
        stamp, precision = value.get("time"), value.get("precision")
        size = {9: 4, 10: 7, 11: 10}.get(precision) if type(precision) is int else None
        if (size is None or not isinstance(stamp, str) or not re.match(r"\+\d{4}-\d{2}-\d{2}T", stamp)
                or stamp[1:size + 1] <= today[:size]):
            return False
    return bool(dates)


class FilmDates:
    """Marks films of the current year that are not out yet, from one bounded extra request (#10295)."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._known = {}  # Wikidata id -> (expires, due)

    def _read(self, ids, fetch):
        try:
            data = fetch(_url(action="wbgetentities", ids="|".join(ids),
                              props="claims|labels|aliases", languages="en"))
        except Exception:  # noqa: BLE001 - without a date the film keeps its place
            data = None
        entities = data.get("entities") if isinstance(data, dict) else None
        today, now = _today(), self._clock()
        with self._lock:
            for qid in ids:
                entity = entities.get(qid) if isinstance(entities, dict) else None
                claims = entity.get("claims") if isinstance(entity, dict) else None
                known = isinstance(claims, dict)
                self._known[qid] = (now + (_DATES_TTL if known else _DATES_FAULT_TTL),
                                    known and film_due(claims, today))
            while len(self._known) > _DATES_MAX:
                self._known.pop(next(iter(self._known)))

    def mark(self, works, fetch, runtime):
        """``works`` with ``unreleased`` on films due later this year; unchanged when that is unknown."""
        year, now = int(_today()[:4]), self._clock()
        ids = [work["wikidata_id"] for work in works if work.get("kind") == "film" and work.get("year") == year
               and work.get("wikidata_id") and not work.get("unreleased")][:_MAX_CANDIDATES]
        with self._lock:
            missing = [qid for qid in ids if self._known.get(qid, (now, None))[0] <= now]
        if missing:
            future = runtime.submit("network", runtime.scope(_DATES_BUDGET), lambda _: self._read(missing, fetch))
            if future is not None:
                wait([future], timeout=_DATES_BUDGET)
        with self._lock:
            due = {qid for qid in ids if self._known.get(qid, (0, False))[1]}
        return [{**work, "unreleased": True} if work.get("wikidata_id") in due else work
                for work in works] if due else works


def _durations(claims):
    """Runtimes Wikidata marks preferred, otherwise every current one."""
    rows = claims.get("P2047", [])
    preferred = [row for row in rows if isinstance(row, dict) and row.get("rank") == "preferred"
                 ] if isinstance(rows, list) else []
    return {_runtime(v) for v in _values({"P2047": preferred} if preferred else claims, "P2047")}


def _listed_films(name, year, fetch):
    """#8838: search films only, for a title too common for the general search."""
    wanted, ids = _norm(name), set()
    for qid, page in find_film_wikidata._search(name, fetch).items():
        terms = page.get("entityterms") if isinstance(page, dict) else None
        if not isinstance(terms, dict) or not re.fullmatch(r"Q[1-9]\d{0,11}", str(page.get("title"))):
            continue
        label = next(iter(terms.get("label") or []), None)
        described = next(iter(terms.get("description") or []), "")
        if _norm(label) == wanted and str(described).startswith(f"{year} "):
            ids.add(page["title"])
    return ids


def _runtime(value):
    unit = value.get("unit")
    amount = value.get("amount")
    if not isinstance(unit, str) or not isinstance(amount, str) or len(amount) > 32:
        return None
    match = re.fullmatch(r"https?://www\.wikidata\.org/entity/(Q\d+)", unit)
    scale = _UNIT_SECONDS.get(match[1]) if match else None
    if scale is None:
        return None
    try:
        seconds = float(amount) * scale
    except (ValueError, OverflowError):
        return None
    return seconds if math.isfinite(seconds) and 0 < seconds <= 7 * 86400 else None


def _film_claims(name, year, fetch, cancelled):
    """Resolve one exact film work, independently of any enrichment field."""
    if (not isinstance(name, str) or not 1 <= len(name) <= 200
            or (year is not None and (type(year) is not int or not 1920 <= year <= 2049))
            or cancelled()):
        return None
    normalized = _norm(name)
    if not normalized:
        return None
    # The catalogue allowlist refuses these, and matching ignores punctuation:
    # without this "Mission: Impossible" never got a runtime, poster or IMDb ID.
    name = " ".join(re.sub(r"[/\\:@]+", " ", name).split())
    result = fetch(_url(action="wbsearchentities", search=name, language="en",
                        type="item", limit=20))
    rows = result.get("search") if isinstance(result, dict) else None
    if not isinstance(rows, list) or cancelled():
        return None
    ids = set()
    for row in rows[:20]:
        if not isinstance(row, dict):
            continue
        match = row.get("match")
        alias = match.get("text") if isinstance(match, dict) else None
        if normalized not in {_norm(row.get("label")), _norm(alias)}:
            continue
        qid = row.get("id")
        if isinstance(qid, str) and re.fullmatch(r"Q[1-9]\d{0,11}", qid):
            ids.add(qid)
    if not ids or len(ids) > _MAX_CANDIDATES or result.get("search-continue") is not None:
        # Without a year, a shortened list could hide another film of this name.
        ids = _listed_films(name, year, fetch) if year is not None else set()
        if not ids or len(ids) > _MAX_CANDIDATES or cancelled():
            return None
    data = fetch(_url(action="wbgetentities", ids="|".join(sorted(ids)),
                      props="claims|labels|aliases", languages="en|mul"))
    entities = data.get("entities") if isinstance(data, dict) else None
    if not isinstance(entities, dict) or cancelled():
        return None
    matches = []
    for qid in ids:
        entity = entities.get(qid)
        if not isinstance(entity, dict):
            return None
        labels, aliases = entity.get("labels"), entity.get("aliases")
        label = (labels.get("en") or labels.get("mul")) if isinstance(labels, dict) else None
        aliases = aliases.get("en", []) if isinstance(aliases, dict) else []
        names = [label, *(aliases if isinstance(aliases, list) else [])]
        if not any(isinstance(row, dict) and _norm(row.get("value")) == normalized for row in names):
            continue
        claims = entity.get("claims")
        if not isinstance(claims, dict):
            return None
        if not any(isinstance(v.get("id"), str) and v["id"] in _FILM_TYPES
                   for v in _values(claims, "P31")):
            continue
        years = {y for v in _values(claims, "P577") if (y := _year(v)) is not None}
        if not years:
            return None  # a same-title film with unknown year could be this film
        # Festival premieres, theatrical releases and territory dates can
        # differ. Require an explicitly documented year on the same entity.
        if year is not None and year not in years:
            continue
        matches.append(claims)
    return matches[0] if len(matches) == 1 and not cancelled() else None


def film_duration(name, year, fetch, cancelled):
    """Return a unique identified film's unambiguous runtime, otherwise None."""
    claims = _film_claims(name, year, fetch, cancelled)
    if claims is None or cancelled():
        return None
    durations = _durations(claims)
    return next(iter(durations)) if len(durations) == 1 else None


def film_imdb_id(name, year, fetch, cancelled):
    """Cross-ID from Wikidata only; never scrape IMDb or infer a bare-title ID."""
    if type(year) is not int:
        return None
    claims = _film_claims(name, year, fetch, cancelled)
    if claims is None or cancelled():
        return None
    rows = claims.get("P345", [])
    if not isinstance(rows, list):
        return None
    ids = set()
    for row in rows:
        if not isinstance(row, dict):
            return None
        if row.get("rank") == "deprecated":
            continue
        snak = row.get("mainsnak")
        if not isinstance(snak, dict) or snak.get("snaktype") != "value":
            return None
        data = snak.get("datavalue")
        value = data.get("value") if isinstance(data, dict) else None
        if not isinstance(value, str) or not re.fullmatch(r"tt[0-9]{7,10}", value):
            return None
        ids.add(value)
    return next(iter(ids)) if len(ids) == 1 and not cancelled() else None


def film_metadata(name, year, fetch, cancelled):
    """Small exact Wikidata fallback when Apple/TVmaze has no exact film row."""
    if year is not None and type(year) is not int:
        return None
    claims = _film_claims(name, year, fetch, cancelled)
    if claims is None or cancelled():
        return None
    years = {value for row in _values(claims, "P577")
             if (value := _year(row)) is not None and 1920 <= value <= 2049}
    if year is not None:
        resolved_year = year if year in years else None
    else:
        resolved_year = next(iter(years)) if len(years) == 1 else None
    if resolved_year is None:
        return None
    durations = _durations(claims)
    duration = next(iter(durations)) if len(durations) == 1 else None
    ids = set()
    for row in claims.get("P345", []) if isinstance(claims.get("P345", []), list) else ():
        if not isinstance(row, dict) or row.get("rank") == "deprecated":
            continue
        snak = row.get("mainsnak")
        data = snak.get("datavalue") if isinstance(snak, dict) else None
        value = data.get("value") if isinstance(data, dict) else None
        if isinstance(value, str) and re.fullmatch(r"tt[0-9]{7,10}", value):
            ids.add(value)
    imdb_id = next(iter(ids)) if len(ids) == 1 else None
    provenance = {"title": "Wikidata", "year": "Wikidata"}
    if duration is not None:
        provenance["runtime"] = "Wikidata"
    if imdb_id is not None:
        provenance["imdb_id"] = "Wikidata"
    return {"kind": "film", "title": name, "year": resolved_year,
            "runtime": duration, "description": None, "genres": [],
            "provider": "Wikidata", "provider_id": None, "imdb_id": imdb_id,
            "provenance": provenance, **({"unreleased": True} if film_due(claims, _today()) else {})}


def commons_filename(value):
    """A single bounded raster filename, never a URL, namespace or path."""
    if not isinstance(value, str) or not 1 <= len(value) <= 240:
        return None
    if any(not c.isprintable() or c in "/\\:@?#%|" for c in value):
        return None
    name = value.replace(" ", "_")
    if name.startswith(".") or not re.search(r"\.(?:jpe?g|png|webp)$", name, re.I):
        return None
    return name


def commons_image_url(value, expected=None):
    """Validate an original public Commons raster's exact hashed storage path."""
    if not isinstance(value, str) or len(value) > 2048:
        return None
    try:
        parts = urlsplit(value)
        if (parts.scheme != "https" or parts.netloc != "upload.wikimedia.org"
                or parts.query or parts.fragment):
            return None
        segments = parts.path.split("/")
        if len(segments) != 6 or segments[:3] != ["", "wikipedia", "commons"]:
            return None
        name = commons_filename(unquote(segments[5], errors="strict"))
        if name is None or (expected is not None and name != expected):
            return None
        digest = hashlib.md5(name.encode("utf-8"), usedforsecurity=False).hexdigest()
        if segments[3:5] != [digest[0], digest[:2]]:
            return None
        return "https://upload.wikimedia.org/wikipedia/commons/" + "/".join(
            [digest[0], digest[:2], quote(name, safe="")])
    except (ValueError, UnicodeError):
        return None


def film_image_url(name, year, fetch, cancelled):
    """Independently identify one film and one non-attribution Commons image.

    Only an explicitly licensed, bounded original is eligible. Public-domain
    classification is the provider's assertion, not a legal determination.
    """
    if type(year) is not int or cancelled():
        return None
    claims = _film_claims(name, year, fetch, cancelled)
    if claims is None or cancelled():
        return None
    rows = claims.get("P18")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 10:
        return None
    files = set()
    for row in rows:
        if not isinstance(row, dict):
            return None
        if row.get("rank") == "deprecated":
            continue
        snak = row.get("mainsnak")
        data = snak.get("datavalue") if isinstance(snak, dict) and snak.get("snaktype") == "value" else None
        file = commons_filename(data.get("value")) if isinstance(data, dict) else None
        if file is None:
            return None
        files.add(file)
    if len(files) != 1 or cancelled():
        return None
    file = next(iter(files))
    url = "https://commons.wikimedia.org/w/api.php?" + urlencode({
        "format": "json", "action": "query", "titles": "File:" + file,
        "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata",
        "iiextmetadatafilter": "LicenseShortName|AttributionRequired",
    })
    doc = fetch(url)
    query = doc.get("query") if isinstance(doc, dict) else None
    pages = query.get("pages") if isinstance(query, dict) else None
    if not isinstance(pages, dict) or len(pages) != 1 or cancelled():
        return None
    page = next(iter(pages.values()))
    if not isinstance(page, dict) or page.get("ns") != 6:
        return None
    title = page.get("title")
    if not isinstance(title, str) or not title.startswith("File:") or commons_filename(title[5:]) != file:
        return None
    images = page.get("imageinfo")
    if not isinstance(images, list) or len(images) != 1 or not isinstance(images[0], dict):
        return None
    image = images[0]
    meta = image.get("extmetadata")
    if not isinstance(meta, dict):
        return None
    def field(key):
        item = meta.get(key)
        value = item.get("value") if isinstance(item, dict) else None
        return value.casefold().strip() if isinstance(value, str) else ""
    if field("LicenseShortName") not in {"public domain", "cc0", "cc0 1.0"} or field("AttributionRequired") != "false":
        return None
    width, height, size = (image.get(key) for key in ("width", "height", "size"))
    if (any(type(v) is not int for v in (width, height, size))
            or not 0 < width <= 4096 or not 0 < height <= 4096 or width * height > 8_000_000
            or not 0 < size <= 1_572_864):
        return None
    suffix = file.rsplit(".", 1)[1].lower()
    mime = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}[suffix]
    if image.get("mime") != mime:
        return None
    return commons_image_url(image.get("url"), file) if not cancelled() else None
