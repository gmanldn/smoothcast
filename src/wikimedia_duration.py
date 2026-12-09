"""Bounded, exact-title/year film runtime lookup via Wikimedia's Wikidata API.

No receiver URLs, HTML scraping, fuzzy first-result guessing or extra dependencies.
Only the injected qualified HTTPS fetcher performs I/O. Runtime is an estimate.
"""
from __future__ import annotations

import math
import re
from urllib.parse import urlencode

_API = "https://www.wikidata.org/w/api.php?"
_FILM_TYPES = {"Q11424", "Q24869", "Q24862"}
_UNIT_SECONDS = {"Q7727": 60, "Q11574": 1, "Q25235": 3600}
_MAX_CANDIDATES = 5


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
        return None
    data = fetch(_url(action="wbgetentities", ids="|".join(sorted(ids)),
                      props="claims|labels|aliases", languages="en"))
    entities = data.get("entities") if isinstance(data, dict) else None
    if not isinstance(entities, dict) or cancelled():
        return None
    matches = []
    for qid in ids:
        entity = entities.get(qid)
        if not isinstance(entity, dict):
            return None
        labels, aliases = entity.get("labels"), entity.get("aliases")
        label = labels.get("en") if isinstance(labels, dict) else None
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
    durations = {_runtime(v) for v in _values(claims, "P2047")}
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
