"""TMDB watch-provider adapter for Find availability (#7708).

Pure and network-free: the caller injects ``http_get(url, timeout=, max_bytes=)
-> bytes|str``. Builds a ``provider(query) -> rows`` for
``find_availability.find_availability``. Off by default: no key, no provider.
HTTPS and api.themoviedb.org only; bounded body; any failure yields no rows.
The API key is only placed in the request URL handed to the getter and is never
logged, raised or returned.
"""
from __future__ import annotations

import json
from urllib.parse import urlencode

TMDB_HOST = "api.themoviedb.org"
BASE = f"https://{TMDB_HOST}/3"
MAX_BYTES = 256 * 1024
TIMEOUT = 4.0
_KINDS = {"film": "movie", "tv": "tv"}
_OFFERS = (("flatrate", "subscription"), ("free", "free"), ("ads", "free"),
           ("rent", "rent"), ("buy", "buy"))


def _get_json(http_get, url: str, timeout: float):
    try:
        body = http_get(url, timeout=timeout, max_bytes=MAX_BYTES)
        if isinstance(body, str):
            body = body.encode("utf-8")
        if not isinstance(body, (bytes, bytearray)) or len(body) > MAX_BYTES:
            return None
        data = json.loads(bytes(body))
    except Exception:  # noqa: BLE001 - any failure is an empty result
        return None
    return data if isinstance(data, dict) else None


def _url(path: str, key: str, **params) -> str:
    return f"{BASE}{path}?" + urlencode({"api_key": key, **params})


def _year(text):
    try:
        return int(str(text)[:4])
    except (TypeError, ValueError):
        return None


def make_provider(api_key, http_get):
    """Return ``provider(query) -> rows``; empty rows when disabled or failing."""
    key = str(api_key or "").strip()

    def provider(query: dict) -> list:
        kind = _KINDS.get(query.get("media_type"))
        title = str(query.get("title") or "").strip()
        country = str(query.get("country") or "").upper()
        if not key or http_get is None or kind is None or not title or len(country) != 2:
            return []
        try:
            timeout = max(0.1, min(float(query.get("timeout") or TIMEOUT), TIMEOUT))
        except (TypeError, ValueError):
            timeout = TIMEOUT
        params = {"query": title}
        if query.get("year") is not None:
            try:
                params["year" if kind == "movie" else "first_air_date_year"] = int(query["year"])
            except (TypeError, ValueError):
                pass
        found = _get_json(http_get, _url(f"/search/{kind}", key, **params), timeout)
        results = (found or {}).get("results")
        if not isinstance(results, list):
            return []
        hit = next((r for r in results if isinstance(r, dict) and isinstance(r.get("id"), int)), None)
        if hit is None:
            return []
        data = _get_json(http_get, _url(f"/{kind}/{hit['id']}/watch/providers", key), timeout)
        entry = ((data or {}).get("results") or {}).get(country)
        if not isinstance(entry, dict):
            return []
        link = entry.get("link")
        name = hit.get("title") if kind == "movie" else hit.get("name")
        released = hit.get("release_date") if kind == "movie" else hit.get("first_air_date")
        rows = []
        for field, offer_type in _OFFERS:
            for p in entry.get(field) or []:
                if isinstance(p, dict) and p.get("provider_name"):
                    rows.append({
                        "title": name, "media_type": query.get("media_type"),
                        "year": _year(released), "country": country,
                        "provider": str(p["provider_name"]), "offer_type": offer_type,
                        "link": link, "link_type": "availability",
                        "season": query.get("season"), "episode": query.get("episode"),
                    })
        return rows

    return provider
