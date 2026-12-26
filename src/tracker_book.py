"""The owner's own announce trackers: validation, measurements and order of use (#9559).

Every address is untrusted input and must pass ``canonical`` before it is stored
or reaches a worker's argv. Trackers find peers for a torrent already chosen;
they are not title search, a licence or a seed observation. SmoothCast keeps no
tracker list of its own: these are the owner's, plus whatever an addon's stream
names for its own torrent.
"""
from __future__ import annotations

import ipaddress
import math
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

import paths
import tracker_probe
from store import Store

MAX_ACTIVE = 40           # trackers from elsewhere (an addon's stream) top a worker up to this many
MAX_OWNER = 100           # the owner's own list; every one of them is handed to a worker
OWNER_PROBE_EVERY = 6 * 3600
STALE_SECONDS = 14 * 86400
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}\Z", re.ASCII)
_PATH = re.compile(r"/[A-Za-z0-9._/-]{0,64}\Z", re.ASCII)
_PRIVATE_SUFFIX = (".local", ".localhost", ".internal", ".lan", ".home", ".onion", ".i2p")
_SCHEMES = {"http": 80, "https": 443, "udp": None}


def canonical(item: object) -> str | None:
    """Return a safe canonical announce URL, or None. Never raises, no DNS lookup."""
    if (not isinstance(item, str) or not 1 <= len(item) <= 256
            or any(ord(c) <= 32 or ord(c) >= 127 for c in item)
            or any(c in item for c in (",", "\\", "%", "@", "?", "#", "[", "]"))):
        return None
    try:
        url = urlsplit(item)
        host = (url.hostname or "").lower()
        port = url.port
    except ValueError:
        return None
    if url.scheme not in _SCHEMES or url.username or url.password or url.query or url.fragment:
        return None
    if not host:
        return None
    if _HOST.fullmatch(host):
        if host.endswith(_PRIVATE_SUFFIX):
            return None
    else:
        try:
            address = ipaddress.IPv4Address(host)
        except ValueError:
            return None
        if not address.is_global:
            return None
    default = _SCHEMES[url.scheme]
    if port is None:
        if default is None:
            return None  # a UDP tracker needs an explicit port
        port = default
    if not 1 <= port <= 65535:
        return None
    path = url.path or ("/announce" if url.scheme == "udp" else "")
    if url.scheme != "udp" and not path:
        return None
    if not _PATH.fullmatch(path or "/"):
        return None
    shown = "" if port == default else ":" + str(port)
    return f"{url.scheme}://{host}{shown}{path}"


def _num(value: object) -> float:
    if type(value) not in (int, float):
        return 0.0
    value = float(value)
    return value if math.isfinite(value) and value >= 0 else 0.0


def _int(value: object, high: int = 10**9) -> int:
    return min(high, max(0, value)) if type(value) is int else 0


def _entry(url: str, old: object) -> dict:
    """One tracker's last measurement. One that cannot be measured never reads as silent."""
    old = old if isinstance(old, dict) and measurable(url) else {}
    return {"probed": _num(old.get("probed")), "probe_ok": old.get("probe_ok") is True,
            "probe_peers": _int(old.get("probe_peers")), "probe_ms": _int(old.get("probe_ms"), 10**6)}


def health(entry: dict, now: float) -> str:
    """``returning`` peers, ``responding`` without peers, ``silent`` or ``unchecked``."""
    if not entry["probed"] or now - entry["probed"] > STALE_SECONDS:
        return "unchecked"
    if not entry["probe_ok"]:
        return "silent"
    return "returning" if entry["probe_peers"] else "responding"


def measurable(url: str) -> bool:
    """Whether the qualified egress can scrape it: HTTPS with an ``/announce`` path."""
    return tracker_probe.scrape_url(url) is not None


def owner_score(entry: dict, now: float) -> float:
    """How useful one of the owner's trackers has measured, 0 to 100 (#9559).

    The class decides first: returning peers (60 to 100) beats answering without
    peers (40 to 55), beats not yet measured (30), beats not answering (0). Inside
    a class, peers returned count for more than speed: 10,000 peers is full marks
    for volume, and a 500 ms answer is half marks for speed.
    """
    state = health(entry, now)
    if state == "unchecked":
        return 30.0
    if state == "silent":
        return 0.0
    speed = 1.0 / (1.0 + entry["probe_ms"] / 500.0)
    if state == "responding":
        return 40.0 + 15.0 * speed
    volume = min(1.0, math.log10(1 + entry["probe_peers"]) / 4.0)
    return 60.0 + 25.0 * volume + 15.0 * speed


def owner_list(owner, schemes=("http", "https", "udp")) -> list[str]:
    """The owner's trackers, canonical, de-duplicated, in their saved order."""
    result: list[str] = []
    for item in owner if isinstance(owner, (list, tuple)) else ():
        url = canonical(item)
        if url is not None and urlsplit(url).scheme in schemes and url not in result:
            result.append(url)
            if len(result) >= MAX_OWNER:
                break
    return result


class Book:
    """Persisted measurements of the owner's trackers. Advisory: it never relaxes ``canonical``."""

    def __init__(self, path: Path | None = None, *, clock=time.time):
        self.store = Store(path if path is not None else paths.state_dir() / "magnet-trackers.json")
        self.clock = clock

    def _rows(self, urls: list[str]) -> dict[str, dict]:
        kept = self.store.read().get("owner")
        kept = kept if isinstance(kept, dict) else {}
        return {url: _entry(url, kept.get(url)) for url in urls}

    def owner_ranked(self, owner, *, schemes=("http", "https", "udp")) -> list[str]:
        """The owner's trackers in order of use: best measured first, saved order for ties."""
        urls = owner_list(owner, schemes)
        now, rows = self.clock(), self._rows(urls)
        return sorted(urls, key=lambda url: -owner_score(rows[url], now))   # sorted() is stable

    def record_probe(self, url: str, *, ok: bool, peers: int = 0, millis: int = 0, owner=()) -> None:
        """Remember a check of one of the owner's trackers; results for unlisted ones are dropped."""
        result = {"probed": self.clock(), "probe_ok": bool(ok), "probe_ms": _int(millis, 10**6),
                  "probe_peers": _int(peers) if ok else 0}
        listed = owner_list(owner)

        def update(data):
            kept = data.get("owner")
            kept = {u: _entry(u, row) for u, row in (kept.items() if isinstance(kept, dict) else ()) if u in listed}
            if url in listed:
                kept[url] = result
            data["owner"] = kept
            data.pop("trackers", None)   # the managed list older builds kept here is no longer used

        self.store.update(update)

    def owner_due_for_probe(self, owner, limit: int = MAX_OWNER, *, every: float = OWNER_PROBE_EVERY,
                            before: float | None = None) -> list[str]:
        """The owner's trackers to check now: never checked first, then the longest unchecked.

        ``before`` asks instead for every one not checked since that time.
        """
        urls = [url for url in owner_list(owner) if measurable(url)]
        now, rows = self.clock(), self._rows(urls)
        stale = [(rows[url]["probed"], index, url) for index, url in enumerate(urls)
                 if (now - rows[url]["probed"] >= every if before is None else rows[url]["probed"] < before)]
        return [url for _, _, url in sorted(stale)[:max(0, limit)]]

    def owner_snapshot(self, owner) -> list[dict]:
        """The owner's trackers in order of use, with what was measured for each."""
        now = self.clock()
        urls = owner_list(owner)
        rows = self._rows(urls)
        ranked = sorted(urls, key=lambda url: -owner_score(rows[url], now))
        return [{"url": url, "rank": place, "health": health(rows[url], now),
                 "peers": rows[url]["probe_peers"], "probe_ms": rows[url]["probe_ms"],
                 "probed": rows[url]["probed"], "score": round(owner_score(rows[url], now), 1),
                 "measurable": measurable(url)}
                for place, url in enumerate(ranked, 1)]
