"""Normalise legal streaming availability offers for a Find result (#7708).

Pure, GTK-free and network-free. The caller injects ``provider(query) -> rows``;
no provider, API or scraping is chosen here (owner decision pending). Offers are
bounded, identity-checked, HTTPS/allowlist validated and deduplicated, and
provider failure never raises.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from urllib.parse import urlsplit

OFFER_TYPES = ("subscription", "free", "rent", "buy")
LINK_TYPES = ("title", "search", "availability")
MEDIA_TYPES = ("film", "tv", "music")
MAX_ROWS = 50
DEFAULT_TIMEOUT = 5.0


@dataclass(frozen=True)
class Offer:
    provider: str
    offer_type: str
    link: str
    link_type: str
    country: str
    price: str | None = None


@dataclass(frozen=True)
class Availability:
    status: str  # ok | none | unsupported_country | timeout | error | cancelled
    offers: tuple[Offer, ...] = ()


def _norm(s) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


def safe_https(url, allowed_hosts) -> bool:
    """True only for plain https URLs whose host is on the allowlist."""
    try:
        p = urlsplit(str(url))
        host = (p.hostname or "").lower()
    except ValueError:
        return False
    if p.scheme != "https" or not host or p.username or p.password:
        return False
    return any(host == h or host.endswith("." + h) for h in allowed_hosts)


def _normalise(row, work: dict, country: str, allowed_hosts) -> Offer | None:
    if not isinstance(row, dict):
        return None
    if _norm(row.get("title")) != _norm(work.get("title")):
        return None
    if row.get("media_type") != work.get("media_type"):
        return None
    year = work.get("year")
    if year is not None and row.get("year") is not None and row.get("year") != year:
        return None  # remake / same-name work
    for key in ("season", "episode"):
        if work.get(key) != row.get(key):
            return None
    if str(row.get("country") or "").upper() != country:
        return None
    provider = str(row.get("provider") or "").strip()
    offer_type = row.get("offer_type")
    link_type = row.get("link_type")
    if not provider or offer_type not in OFFER_TYPES or link_type not in LINK_TYPES:
        return None
    link = row.get("link")
    if not safe_https(link, allowed_hosts):
        return None
    price = row.get("price")
    return Offer(provider, offer_type, str(link), link_type, country,
                 str(price) if price is not None and offer_type in ("rent", "buy") else None)


def find_availability(work: dict, provider, *, country: str, allowed_hosts,
                      supported_countries=None, timeout: float = DEFAULT_TIMEOUT,
                      max_rows: int = MAX_ROWS, cancelled=None) -> Availability:
    """Offers for ``work`` (title, media_type, optional year/season/episode)."""
    country = str(country or "").upper()
    if work.get("media_type") not in MEDIA_TYPES or not _norm(work.get("title")):
        return Availability("none")
    if supported_countries is not None and country not in supported_countries:
        return Availability("unsupported_country")
    if cancelled is not None and cancelled():
        return Availability("cancelled")
    box: dict = {}

    def run():
        try:
            box["rows"] = list(provider({**work, "country": country}))[:max(0, int(max_rows))]
        except Exception:  # noqa: BLE001 - provider failure is isolated
            box["error"] = True

    t = threading.Thread(target=run, daemon=True, name="find-availability")
    t.start()
    t.join(max(0.0, timeout))
    if t.is_alive():
        return Availability("timeout")
    if box.get("error"):
        return Availability("error")
    if cancelled is not None and cancelled():
        return Availability("cancelled")
    seen: dict = {}
    for row in box.get("rows", []):
        o = _normalise(row, work, country, allowed_hosts)
        if o is None:
            continue
        key = (o.provider.lower(), o.offer_type)
        old = seen.get(key)
        # prefer a verified title link over search/availability fallbacks
        if old is None or (old.link_type != "title" and o.link_type == "title"):
            seen[key] = o
    offers = tuple(seen.values())
    return Availability("ok" if offers else "none", offers)
