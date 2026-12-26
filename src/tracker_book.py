"""Managed, ranked book of public BitTorrent announce trackers (#2270).

Candidates come only from the fixed ``SOURCES`` registry of published tracker
lists, fetched through the qualified egress launcher. Every harvested line is
untrusted input: it must pass ``canonical`` before it is stored or ever reaches
a worker's argv. Trackers widen peer discovery for a chosen authorised magnet;
they are not title search, a licence or a seed observation.
"""
from __future__ import annotations

import ipaddress
import math
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import paths
import task_runtime
import tracker_probe
from store import Store
from tracker_store import TrackerStore

MAX_BOOK = 100            # trackers kept at all times
MAX_ACTIVE = 40           # managed trackers top a worker up to this many; each learns the infohash and IP
MAX_OWNER = 100           # the owner's own list; every one of them is handed to a worker (#9559)
OWNER_PROBE_EVERY = 6 * 3600
MAX_LIST_BYTES = 256 * 1024
MAX_HELD_URLS = 300       # longer lists are refetched whole rather than held for revalidation
_ETAG = re.compile(r'(?:W/)?"[\x21\x23-\x7e]{0,128}"\Z')
BLACKLIST_URL = "https://raw.githubusercontent.com/ngosang/trackerslist/master/blacklist.txt"
REFRESH_SECONDS = 24 * 3600
RETRY_SECONDS = 3600      # after a failed refresh
STALE_SECONDS = 14 * 86400
MAX_FAILURES = 8
MAX_BACKOFF = 6 * 3600

# name -> (https URL, weight). Weight rewards upstream liveness measurement.
SOURCES = {
    "newtrackon-stable": ("https://newtrackon.com/api/stable", 3.0),
    "ngosang-best": ("https://raw.githubusercontent.com/ngosang/trackerslist/master/trackers_best.txt", 2.0),
    "ngosang-all": ("https://raw.githubusercontent.com/ngosang/trackerslist/master/trackers_all.txt", 1.0),
}
# Published mirrors are alternate transports, not independent ranking votes.
_MIRRORS = {
    name: (
        f"https://ngosang.github.io/trackerslist/trackers_{suffix}.txt",
        f"https://cdn.jsdelivr.net/gh/ngosang/trackerslist@master/trackers_{suffix}.txt",
    )
    for name, suffix in (("ngosang-best", "best"), ("ngosang-all", "all"))
}
# Release bootstrap reviewed 2026-12-05 against both published feeds above.
# These are historical list observations, never local reachability or seed counts.
BOOTSTRAP_OBSERVED_AT = 1796428800
BOOTSTRAP_TRACKERS = (
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://open.demonii.com:1337/announce",
    "udp://tracker.qu.ax:6969/announce",
    "udp://tracker.corpscorp.online:80/announce",
    "udp://tracker.ducks.party:1984/announce",
    "udp://tracker-udp.gbitt.info:80/announce",
    "http://bt1.archive.org:6969/announce",
    "http://bt2.archive.org:6969/announce",
    "https://1.tracker.eu.org/announce",
    "https://tracker.vectahosting.eu/announce",
)
_MAX_WEIGHT = sum(w for _, w in SOURCES.values())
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


def parse_list(text: object) -> list[str]:
    """Canonical, de-duplicated trackers from a newline/blank-line separated list."""
    if not isinstance(text, str):
        return []
    seen: dict[str, None] = {}
    for line in text.splitlines()[:5000]:
        value = canonical(line.strip())
        if value:
            seen.setdefault(value)
    return list(seen)


def read_reply(raw: bytes) -> tuple[bytes, bytes, str]:
    """Split a conditional fetch into body, status and ETag (the trailing write-out line)."""
    body, _, tail = raw.rpartition(b"\n")
    status, _, etag = tail.partition(b" ")
    etag = etag.decode("ascii", "replace")
    return body, status, etag if _ETAG.match(etag) else ""


def _num(value: object) -> float:
    if type(value) not in (int, float):
        return 0.0
    value = float(value)
    return value if math.isfinite(value) and value >= 0 else 0.0


def _int(value: object, high: int = 10**9) -> int:
    return min(high, max(0, value)) if type(value) is int else 0


def _entry(old: object) -> dict:
    old = old if isinstance(old, dict) else {}
    sources = old.get("sources")
    sources = {k: _num(v) for k, v in sources.items() if k in SOURCES} if isinstance(sources, dict) else {}
    return {"first_seen": _num(old.get("first_seen")), "last_seen": _num(old.get("last_seen")),
            "sources": sources, "uses": _int(old.get("uses")),
            "last_use": _num(old.get("last_use")), "last_success": _num(old.get("last_success")),
            "last_failure": _num(old.get("last_failure")),
            "failures": _int(old.get("failures"), MAX_FAILURES),
            "probed": _num(old.get("probed")), "probe_ok": old.get("probe_ok") is True,
            "probe_peers": _int(old.get("probe_peers")), "probe_ms": _int(old.get("probe_ms"), 10**6)}


def health(entry: dict, now: float) -> str:
    """``returning`` peers, ``responding`` without peers, ``silent`` or ``unchecked``."""
    if not entry["probed"] or now - entry["probed"] > STALE_SECONDS:
        return "unchecked"
    if not entry["probe_ok"]:
        return "silent"
    return "returning" if entry["probe_peers"] else "responding"


def score(entry: dict, now: float) -> float:
    """Priority score: upstream liveness, freshness, our own usage, minus failures."""
    listed = sum(SOURCES[k][1] for k, seen in entry["sources"].items()
                 if now - seen < STALE_SECONDS)
    liveness = 50.0 * listed / _MAX_WEIGHT
    age = max(0.0, now - entry["last_seen"])
    fresh = 20.0 * max(0.0, 1.0 - age / STALE_SECONDS)
    used = 20.0 * min(1.0, math.log1p(entry["uses"]) / math.log1p(50))
    proven = 10.0 if entry["last_success"] and now - entry["last_success"] < 7 * 86400 else 0.0
    seen = {"returning": 8.0, "silent": -8.0}.get(health(entry, now), 0.0)  # our own probe outranks hearsay
    return liveness + fresh + used + proven + seen - 12.0 * entry["failures"]


def measurable(url: str) -> bool:
    """Whether the qualified egress can scrape it: HTTPS with an ``/announce`` path."""
    return tracker_probe.scrape_url(url) is not None


def _without_unmeasurable(url: str, row: dict) -> dict:
    """Drop a probe result for a tracker that cannot be probed (older builds recorded them silent)."""
    if not measurable(url):
        row.update(probed=0.0, probe_ok=False, probe_peers=0, probe_ms=0)
    return row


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
    """Persisted tracker ranking. Advisory: it never relaxes ``canonical``."""

    def __init__(self, path: Path | None = None, *, clock=time.time):
        if path is None:
            root = paths.state_dir()
            self.store = TrackerStore(root / "magnet-trackers.sqlite3", root / "magnet-trackers.json")
        elif Path(path).suffix == ".sqlite3":
            self.store = TrackerStore(Path(path), Path(path).with_suffix(".json"))
        else:
            self.store = Store(path)  # compatibility for explicit legacy paths
        self.clock = clock

    # -- reads ---------------------------------------------------------
    def _rows(self, data: dict) -> dict[str, dict]:
        rows = data.get("trackers")
        rows = rows if isinstance(rows, dict) else {}
        blocked = self.blocked(data)
        return {u: _without_unmeasurable(u, _entry(v)) for u, v in rows.items()
                if isinstance(u, str) and canonical(u) == u and u not in blocked}

    def blocked(self, data=None) -> frozenset[str]:
        rows = (self.store.read() if data is None else data).get("blacklist", [])
        return frozenset(u for u in rows if canonical(u) == u and isinstance(u, str)) if isinstance(rows, list) else frozenset()

    def blacklist_due(self) -> bool:
        data = self.store.read()
        attempt, success = _num(data.get("blacklist_attempt")), _num(data.get("blacklist_success"))
        now = self.clock()
        return not attempt or now < attempt or now - attempt >= (RETRY_SECONDS if attempt > success else REFRESH_SECONDS)

    def enabled(self) -> bool:
        return self.store.read().get("enabled", True) is True

    def ready(self, row: dict, now: float) -> bool:
        failures = row["failures"]
        if not failures:
            return True
        delay = min(MAX_BACKOFF, 600 * 2 ** (failures - 1))
        elapsed = now - row["last_failure"]
        return elapsed < 0 or elapsed >= delay  # a clock reset never mutes a tracker forever

    def bootstrap(self) -> None:
        """Install release observations once, without claiming a successful refresh."""
        data = self.store.read()
        if data.get("enabled", True) is not True or "trackers" in data:
            return
        now = self.clock()

        def update(latest):
            # Recheck inside Store's transaction: a concurrent refresh or owner
            # opt-out must not be overwritten by release defaults.
            if latest.get("enabled", True) is not True or "trackers" in latest:
                return
            observed = min(now, BOOTSTRAP_OBSERVED_AT)
            rows = {}
            for url in BOOTSTRAP_TRACKERS[:MAX_BOOK]:
                if canonical(url) == url:
                    row = _entry(None)
                    row["first_seen"] = row["last_seen"] = observed
                    rows[url] = row
            latest["trackers"] = rows

        self.store.update(update)

    def ranked(self) -> list[tuple[str, float]]:
        now = self.clock()
        rows = self._rows(self.store.read())
        ordered = sorted(rows.items(), key=lambda kv: (-score(kv[1], now), kv[0]))
        return [(u, round(score(r, now), 2)) for u, r in ordered]

    def _owner_rows(self, data: dict, owner: list[str]) -> dict[str, dict]:
        """Measurements for the owner's trackers; a managed row stands in until the owner's own exists."""
        kept = data.get("owner")
        kept = kept if isinstance(kept, dict) else {}
        managed = self._rows(data)
        rows = {}
        for url in owner:
            row = _without_unmeasurable(url, _entry(kept.get(url)))
            if not row["probed"] and url in managed:
                row = managed[url]
            rows[url] = row
        return rows

    def owner_ranked(self, owner, *, schemes=("http", "https", "udp")) -> list[str]:
        """The owner's trackers in order of use: best measured first, saved order for ties."""
        data = self.store.read()
        blocked = self.blocked(data)
        urls = [u for u in owner_list(owner, schemes) if u not in blocked]
        now = self.clock()
        rows = self._owner_rows(data, urls)
        return sorted(urls, key=lambda url: -owner_score(rows[url], now))   # sorted() is stable

    def ordered(self, owner: list[str] | tuple[str, ...] = (), *, limit: int | None = None,
                schemes=("http", "https", "udp")) -> list[str]:
        """Every owner tracker, best measured first, then managed ones up to ``MAX_ACTIVE`` in all.

        With no ``limit`` the owner's whole list is returned even past ``MAX_ACTIVE``:
        the owner chose them, so all are used (#9559). An explicit ``limit`` is a hard
        budget for the whole answer and still never exceeds ``MAX_ACTIVE``.
        """
        if limit is not None and (type(limit) is not int or limit <= 0):
            return []
        self.bootstrap()
        result = self.owner_ranked(owner, schemes=schemes)
        if limit is not None:
            limit = min(limit, MAX_ACTIVE)
            result = result[:limit]
        budget = MAX_ACTIVE if limit is None else limit
        if len(result) >= budget:
            return result
        data = self.store.read()
        if data.get("enabled", True) is True:
            now = self.clock()
            rows = self._rows(data)
            for url, row in sorted(rows.items(), key=lambda kv: (-score(kv[1], now), kv[0])):
                if len(result) >= budget:
                    break
                if (urlsplit(url).scheme in schemes and url not in result
                        and self.ready(row, now)):
                    result.append(url)
        return result

    def held_lists(self) -> dict[str, dict]:
        """Per feed: the endpoint, its ETag and the list a "not modified" answer stands for."""
        rows = self.store.read().get("feed_cache")
        held = {}
        for name, row in (rows.items() if isinstance(rows, dict) else ()):
            if (name in SOURCES and isinstance(row, dict) and isinstance(row.get("url"), str)
                    and isinstance(row.get("etag"), str) and _ETAG.match(row["etag"])
                    and isinstance(row.get("urls"), list)):
                urls = [u for u in row["urls"][:MAX_HELD_URLS] if isinstance(u, str) and canonical(u) == u]
                if urls:
                    held[name] = {"url": row["url"], "etag": row["etag"], "urls": urls}
        return held

    def chosen_sources(self, data: dict | None = None) -> tuple[str, ...]:
        """Published lists the host has not switched off (all of them by default)."""
        off = (data if data is not None else self.store.read()).get("sources_off")
        off = off if isinstance(off, list) else []
        return tuple(name for name in SOURCES if name not in off)

    def set_sources(self, choice: object, *, enabled: bool | None = None) -> bool:
        """Persist list choices and optional harvest switch in one book transaction."""
        if enabled is not None and type(enabled) is not bool:
            raise ValueError("Harvested trackers must be on or off.")
        if (not isinstance(choice, dict) or not choice or set(choice) - set(SOURCES)
                or any(type(v) is not bool for v in choice.values())):
            raise ValueError("Choose tracker lists from the published list names, on or off.")
        def update(data):
            off = {n for n in SOURCES if n not in self.chosen_sources(data)}
            for name, on in choice.items():
                (off.discard if on else off.add)(name)
            if len(off) == len(SOURCES):
                raise ValueError("Keep at least one published tracker list on.")
            data["sources_off"] = sorted(off)
            if enabled is not None:
                data["enabled"] = enabled
        return self.store.update(update)

    def due_sources(self) -> tuple[str, ...]:
        """Only retry failed feeds early; a healthy feed keeps its daily cadence."""
        data = self.store.read()
        chosen = self.chosen_sources(data)
        return tuple(n for n in self._due_all(data) if n in chosen)

    def _due_all(self, data: dict) -> tuple[str, ...]:
        now = self.clock()
        history = data.get("feed_refresh")
        if not isinstance(history, dict):
            # Old books have only a batch timestamp. Preserve their existing
            # cadence until the first per-feed refresh, without delaying a new book.
            attempt, success = _num(data.get("last_attempt")), _num(data.get("last_success"))
            delay = RETRY_SECONDS if attempt > success else REFRESH_SECONDS
            last = max(attempt, success)
            return tuple(SOURCES) if not last or now < last or now - last >= delay else ()
        due = []
        for name in SOURCES:
            row = history.get(name)
            if not isinstance(row, dict) or type(row.get("ok")) is not bool:
                due.append(name)
                continue
            last = _num(row.get("attempt"))
            delay = REFRESH_SECONDS if row["ok"] else RETRY_SECONDS
            if not last or now < last or now - last >= delay:
                due.append(name)
        return tuple(due)

    def due(self) -> bool:
        return bool(self.due_sources())

    @staticmethod
    def _record_feed_attempts(data, attempted, lists, now) -> None:
        if attempted is None:
            return
        previous = data.get("feed_refresh")
        previous = previous if isinstance(previous, dict) else {}
        history = {name: previous[name] for name in SOURCES if name in previous}
        for name in attempted:
            if name in SOURCES:
                history[name] = {"attempt": now, "ok": bool(lists.get(name))}
        data["feed_refresh"] = history

    # -- writes --------------------------------------------------------
    def set_enabled(self, value: bool) -> bool:
        if type(value) is not bool:
            raise ValueError("Harvested trackers must be on or off.")
        return self.store.update(lambda data: data.__setitem__("enabled", value))

    def ingest(self, lists: dict[str, list[str]], *, attempted=None, held=None) -> int:
        """Merge freshly parsed lists (source name -> canonical URLs); keep the best MAX_BOOK."""
        now = self.clock()

        def update(data):
            rows = self._rows(data)
            blocked = self.blocked(data)
            for name, urls in lists.items():
                if name not in SOURCES:
                    continue
                fresh = {u for u in urls[:2000] if isinstance(u, str) and canonical(u) == u and u not in blocked}
                # Successful replacement withdraws that feed's old observations immediately.
                if attempted is not None:
                    for url, row in list(rows.items()):
                        if name in row["sources"] and url not in fresh:
                            del row["sources"][name]
                            if not row["sources"]:
                                del rows[url]
                for url in fresh:
                    row = rows.setdefault(url, _entry(None))
                    row["first_seen"] = row["first_seen"] or now
                    row["last_seen"] = now
                    row["sources"][name] = now
            for url in [u for u, r in rows.items() if now - r["last_seen"] > STALE_SECONDS]:
                del rows[url]
            keep = sorted(rows.items(), key=lambda kv: (-score(kv[1], now), kv[0]))[:MAX_BOOK]
            data["trackers"] = dict(keep)
            data["last_attempt"] = data["last_success"] = now
            self._record_feed_attempts(data, attempted, lists, now)
            cache = data.get("feed_cache")
            cache = dict(cache) if isinstance(cache, dict) else {}
            for name in lists:  # a new body replaces or drops the validator; failures keep it
                cache.pop(name, None)
                if held and name in held:
                    cache[name] = held[name]
            data["feed_cache"] = cache

        self.store.update(update)
        return len(self._rows(self.store.read()))

    def note_failed_refresh(self, *, attempted=None) -> None:
        now = self.clock()

        def update(data):
            data["last_attempt"] = now
            self._record_feed_attempts(data, attempted, {}, now)

        self.store.update(update)

    def record_use(self, urls, *, success: bool | None = None) -> None:
        """Count a worker launch with these trackers; success=True credits a finished download."""
        now = self.clock()

        def update(data):
            rows = self._rows(data)
            for url in urls:
                if url not in rows:
                    continue
                row = rows[url]
                if success is None:
                    row["uses"] = min(10**9, row["uses"] + 1)
                    row["last_use"] = now
                elif success:
                    row["last_success"] = now
                    row["failures"] = 0
            if rows:
                data["trackers"] = rows

        self.store.update(update)

    def record_probe(self, url: str, *, ok: bool, peers: int = 0, millis: int = 0,
                     owner: list[str] | tuple[str, ...] | None = None) -> None:
        """Remember an active check: did it answer, and did the answer name any peers?

        ``owner`` is the owner's current list when the check was of one of theirs: the
        result is then kept for it too, and results for trackers no longer listed are dropped.
        """
        now = self.clock()
        result = {"probed": now, "probe_ok": bool(ok), "probe_ms": _int(millis, 10**6),
                  "probe_peers": _int(peers) if ok else 0}

        def update(data):
            rows = self._rows(data)
            if url in rows:
                rows[url].update(result)
                data["trackers"] = rows
            if owner is not None:
                listed = owner_list(owner)
                kept = data.get("owner")
                kept = {u: _entry(row) for u, row in (kept.items() if isinstance(kept, dict) else ())
                        if u in listed}
                if url in listed:
                    kept.setdefault(url, _entry(None)).update(result)
                data["owner"] = {u: {k: row[k] for k in ("probed", "probe_ok", "probe_ms", "probe_peers")}
                                 for u, row in kept.items()}

        self.store.update(update)

    def owner_due_for_probe(self, owner, limit: int = MAX_OWNER, *, every: float = OWNER_PROBE_EVERY,
                            before: float | None = None) -> list[str]:
        """The owner's trackers to check now: never checked first, then the longest unchecked.

        ``before`` asks instead for every one not checked since that time.
        """
        blocked = self.blocked()
        urls = [url for url in owner_list(owner) if measurable(url) and url not in blocked]
        now = self.clock()
        kept = self.store.read().get("owner")
        kept = kept if isinstance(kept, dict) else {}
        stale = [(_entry(kept.get(url))["probed"], index, url) for index, url in enumerate(urls)
                 if (now - _entry(kept.get(url))["probed"] >= every if before is None
                     else _entry(kept.get(url))["probed"] < before)]
        return [url for _, _, url in sorted(stale)[:max(0, limit)]]

    def owner_snapshot(self, owner) -> list[dict]:
        """The owner's trackers in order of use, with what was measured for each."""
        now = self.clock()
        urls = owner_list(owner)
        rows = self._owner_rows(self.store.read(), urls)
        ranked = sorted(urls, key=lambda url: -owner_score(rows[url], now))
        return [{"url": url, "rank": place, "health": health(rows[url], now),
                 "peers": rows[url]["probe_peers"], "probe_ms": rows[url]["probe_ms"],
                 "probed": rows[url]["probed"], "score": round(owner_score(rows[url], now), 1),
                 "measurable": measurable(url)}
                for place, url in enumerate(ranked, 1)]

    def due_for_probe(self, limit: int = 8, *, every: float = 6 * 3600) -> list[str]:
        """Least recently probed first; a tracker in back-off is left alone."""
        now = self.clock()
        rows = self._rows(self.store.read())
        stale = [(row["probed"], u) for u, row in rows.items()
                 if measurable(u) and now - row["probed"] >= every and self.ready(row, now)]
        return [u for _, u in sorted(stale)[:limit]]

    def record_failure(self, url: str) -> None:
        now = self.clock()

        def update(data):
            rows = self._rows(data)
            if url in rows:
                rows[url]["last_failure"] = now
                rows[url]["failures"] = min(MAX_FAILURES, rows[url]["failures"] + 1)
                data["trackers"] = rows

        self.store.update(update)

    def snapshot(self) -> dict:
        self.bootstrap()
        data = self.store.read()
        rows = self._rows(data)
        now = self.clock()
        ranked = [(u, round(score(row, now), 2)) for u, row in
                  sorted(rows.items(), key=lambda kv: (-score(kv[1], now), kv[0]))][:MAX_BOOK]
        feeds = data.get("feed_refresh") if isinstance(data.get("feed_refresh"), dict) else {}
        chosen = self.chosen_sources(data)
        lists = [{"name": n, "on": n in chosen, "url": SOURCES[n][0],
                  "last_attempt": _num(feeds.get(n, {}).get("attempt")) if isinstance(feeds.get(n), dict) else 0.0,
                  "ok": feeds[n].get("ok") is True if isinstance(feeds.get(n), dict) else None}
                 for n in SOURCES]
        return {"enabled": data.get("enabled", True) is True, "count": len(ranked), "lists": lists,
                "capacity": MAX_BOOK, "active_limit": MAX_ACTIVE,
                "last_refresh": _num(data.get("last_success")),
                "blacklist_count": len(self.blocked(data)), "blacklist_last_refresh": _num(data.get("blacklist_success")),
                "top": [{"url": u, "score": s} for u, s in ranked[:10]],
                "returning": sum(health(rows[u], now) == "returning" for u, _ in ranked if u in rows),
                "entries": [{"url": u, "score": s, "ready": self.ready(rows[u], now),
                             "last_seen": rows[u]["last_seen"], "health": health(rows[u], now),
                             "peers": rows[u]["probe_peers"], "probe_ms": rows[u]["probe_ms"],
                             "probed": rows[u]["probed"]}
                            for u, s in ranked[:MAX_BOOK] if u in rows]}


def refresh(fetch, book: Book | None = None, *, sources=None, conditional=None,
            cancelled=lambda: False) -> int:
    """Fetch selected reviewed feeds (all by default) and retain last-good data.

    ``conditional(url, limit, etag)`` returns a ``read_reply`` payload and sends
    ``If-None-Match`` for a non-empty ETag; only the issuing endpoint gets one.
    """
    book = book or Book()
    chosen = book.chosen_sources()
    selected = tuple(name for name in SOURCES if name in chosen and (sources is None or name in sources))
    lists: dict[str, list[str]] = {}
    held = book.held_lists() if conditional else {}
    keep: dict[str, dict] = {}
    for name in selected:
        url, _weight = SOURCES[name]
        for endpoint in (url, *_MIRRORS.get(name, ())):
            if cancelled():
                return -1
            last = held.get(name)
            sent = last["etag"] if last and last["url"] == endpoint else ""
            etag = ""
            try:
                if conditional:
                    raw, status, etag = read_reply(conditional(endpoint, MAX_LIST_BYTES, sent))
                    if status == b"304" and sent:
                        lists[name], keep[name] = last["urls"], last
                        break
                    if status != b"200":
                        continue
                else:
                    raw = fetch(endpoint, MAX_LIST_BYTES)
                if not isinstance(raw, bytes) or len(raw) > MAX_LIST_BYTES:
                    continue
                urls = parse_list(raw.decode("utf-8"))
            except Exception:  # noqa: BLE001 - try another reviewed transport
                continue
            if urls:
                lists[name] = urls
                if etag and len(urls) <= MAX_HELD_URLS:
                    keep[name] = {"url": endpoint, "etag": etag, "urls": urls}
                break
    if cancelled():
        return -1  # revocation is not a provider failure or a fresh observation
    if not lists:
        if selected:
            book.note_failed_refresh(attempted=selected)
        return -1
    return book.ingest(lists, attempted=selected, held=keep)


def refresh_blacklist(fetch, book: Book, *, conditional=None, cancelled=lambda: False) -> bool:
    """Refresh upstream exclusions independently; retain last-good exclusions on failure."""
    if cancelled():
        return False
    try:
        if conditional:
            raw, status, _ = read_reply(conditional(BLACKLIST_URL, MAX_LIST_BYTES, ""))
            if status != b"200":
                raise ValueError("Blacklist response status")
        else:
            raw = fetch(BLACKLIST_URL, MAX_LIST_BYTES)
        if not isinstance(raw, bytes) or len(raw) > MAX_LIST_BYTES:
            raise ValueError("Blacklist size")
        lines = raw.decode("utf-8").splitlines()
        if len(lines) > 5000:
            raise ValueError("Blacklist line cap")
        urls = set()
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            token = line.split()[0]  # upstream attaches reason comments after the URL
            if not token.startswith(("http://", "https://", "udp://", "ws://", "wss://")):
                raise ValueError("Malformed blacklist")
            value = canonical(token)
            if value:
                urls.add(value)
        if not urls:
            raise ValueError("Empty blacklist")
    except Exception:  # noqa: BLE001 - preserve the last good exclusions
        if not cancelled():
            book.store.update(lambda data: data.__setitem__("blacklist_attempt", book.clock()))
        return False
    if cancelled():
        return False

    def publish(data):
        data["blacklist"] = sorted(urls)
        data["blacklist_attempt"] = data["blacklist_success"] = book.clock()
        if "trackers" in data:
            data["trackers"] = book._rows(data)

    return book.store.update(publish)


_REFRESH_LOCK = threading.Lock()


def refresh_in_background(fetch, book: Book | None = None, *, conditional=None,
                          active=lambda: True, blacklist=False) -> bool:
    """Schedule one due refresh; release admission even if work never starts."""
    book = book or Book()
    if (not active() or not book.enabled() or not (book.due() or book.due_for_probe(1) or (blacklist and book.blacklist_due()))
            or not _REFRESH_LOCK.acquire(blocking=False)):
        return False

    def run(scope) -> None:
        def cancelled():
            return scope.cancelled or not active() or not book.enabled()

        if cancelled():
            return
        if blacklist and book.blacklist_due():
            refresh_blacklist(fetch, book, conditional=conditional, cancelled=cancelled)
        due = book.due_sources()
        if due and not cancelled():
            refresh(fetch, book, sources=due, conditional=conditional, cancelled=cancelled)
        if not cancelled():
            import tracker_probe  # late: it imports this module
            tracker_probe.probe_due(fetch, book, cancelled=cancelled)

    # Runtime may cancel or expire queued work before entering run(). Its
    # Future, not the worker body, owns the lifetime of this admission.
    try:
        runtime = task_runtime.shared()
        future = runtime.submit("network", runtime.scope(deadline=120.0), run)
    except BaseException:  # noqa: BLE001 - release the admission lock, then re-raise
        _REFRESH_LOCK.release()
        raise
    if future is None:
        _REFRESH_LOCK.release()
        return False
    future.add_done_callback(lambda _: _REFRESH_LOCK.release())
    return True
