"""Host switches for list searches, and the quiet daily source check (#9139).

The check asks fixed public hosts only, through the ``fetch`` the caller injects
(the qualified egress launcher). Addon addresses are never read here. The
upstream check only names a new commit and its files: nothing is downloaded as
code and nothing is ever run.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

import paths
import task_runtime
import tracker_book
from store import Store

# id -> (row title, what it does). Every switch is on until the host unticks it.
FEATURES = {
    "auto_search": ("Automatic search",
                    "Find searches online by itself after a pause in typing, and each imported title, episode "
                    "or new release is searched with your addons, one at a time. Off: only SmartFind, Enter and "
                    "the source buttons search online."),
    "film_lists": ("Film list import",
                   "Paste titles, or a Letterboxd or Rotten Tomatoes list copied or exported as CSV. "
                   "SmoothCast does not fetch list pages from those sites."),
    "seasons": ("Whole-season episode search", "Search every episode of a season with your addons."),
    "new_releases": ("New film releases", "Films first released in the last 90 days, from Wikidata, checked daily."),
    "youtube_top": ("YouTube top result", "Add the first YouTube result for a listed title to Up Next."),
    "song_lists": ("Song list import (m3u)",
                   "Find each song in an m3u or plain song list on YouTube and add it to Up Next."),
    "health": ("Daily source check",
               "Once a day while in use, check that each search source answers and whether "
               "rssnyder/fetch-movies has new commits. Also refresh the public ngosang tracker list."),
}
DAY = 86400
MAX_BYTES = 256 * 1024
MAX_RELEASES = 40
TRACKER_MAX_BYTES = 64 * 1024
TRACKER_FEEDS = (
    "https://raw.githubusercontent.com/ngosang/trackerslist/master/trackers_all.txt",
    "https://ngosang.github.io/trackerslist/trackers_all.txt",
    "https://cdn.jsdelivr.net/gh/ngosang/trackerslist@master/trackers_all.txt",
)
# The reviewed head of https://github.com/rssnyder/fetch-movies (2018-08-07).
UPSTREAM_REVIEWED = "f31c51541f7d9ab0fa876b9e0b86168e7c7450be"
UPSTREAM_URL = f"https://api.github.com/repos/rssnyder/fetch-movies/compare/{UPSTREAM_REVIEWED}...master"
SOURCES = {
    "Wikidata": "https://www.wikidata.org/w/api.php?action=query&meta=siteinfo&format=json",
}


def validate_features(value: object) -> dict:
    if (not isinstance(value, dict) or set(value) - set(FEATURES)
            or any(type(on) is not bool for on in value.values())):
        raise ValueError("Turn list search features on or off.")
    return dict(value)


class Features:
    def __init__(self, path: Path | None = None):
        self.store = Store(path if path is not None else paths.state_dir() / "find-extras.json")

    def read(self) -> dict:
        saved = self.store.read().get("features")
        saved = saved if isinstance(saved, dict) else {}
        return {name: saved.get(name) is not False for name in FEATURES}

    def save(self, value: dict) -> bool:
        return self.store.write({"features": {**self.read(), **value}})


_switches: tuple[tuple, dict] = ((), {})


def switch_on(name: str) -> bool:
    """One saved switch, re-read only when the file changed: room status asks several times a second."""
    global _switches
    features = Features()
    try:
        found = features.store.path.stat()
        key: tuple = (str(features.store.path), found.st_ino, found.st_mtime_ns, found.st_size)
    except OSError:
        key = (str(features.store.path),)
    if _switches[0] != key:
        _switches = (key, features.read())
    return _switches[1][name]


def _state(path: Path | None) -> Store:
    return Store(path if path is not None else paths.state_dir() / "find-daily.json")


def releases_url(now: float) -> str:
    today = datetime.fromtimestamp(now, timezone.utc)
    since, until = (day.strftime("%Y-%m-%dT00:00:00Z") for day in (today - timedelta(days=90), today))
    query = ('SELECT ?film ?filmLabel (MIN(?date) AS ?first) WHERE { ?film wdt:P31 wd:Q11424; '
             'wdt:P577 ?date; wikibase:sitelinks ?links. FILTER(?links >= 10) '
             f'FILTER(?date >= "{since}"^^xsd:dateTime && ?date <= "{until}"^^xsd:dateTime) '
             'SERVICE wikibase:label { bd:serviceParam wikibase:language "en". } } '
             f'GROUP BY ?film ?filmLabel ORDER BY DESC(?first) LIMIT {MAX_RELEASES}')
    return "https://query.wikidata.org/sparql?" + urlencode({"format": "json", "query": query})


def parse_releases(raw: bytes) -> list[dict]:
    rows = []
    for item in json.loads(raw)["results"]["bindings"][:MAX_RELEASES]:
        title = str(item["filmLabel"]["value"]).strip()[:200]
        date = str(item["first"]["value"])[:10]
        # An unlabelled item comes back as its bare identifier.
        if title.isprintable() and title and not re.fullmatch(r"Q\d+", title):
            rows.append({"title": title, "date": date})
    return rows


def parse_upstream(raw: bytes) -> dict | None:
    """The new head and its changed file names, or None while nothing is new."""
    data = json.loads(raw)
    if not data["ahead_by"]:
        return None
    head = str(data["commits"][-1]["sha"])
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ValueError("unexpected commit")
    files = [str(item["filename"])[:120] for item in data.get("files", [])[:20]]
    return {"commit": head[:12], "files": [name for name in files if name.isprintable()]}


def _tracker_rows(rows: list[str]) -> list[str]:
    """Keep upstream rank, deduplicate, and reject the whole invalid feed."""
    if not isinstance(rows, list) or not rows:
        raise ValueError("empty tracker feed")
    result: dict[str, None] = {}
    for row in rows:
        url = tracker_book.canonical(row)
        if url is None:
            raise ValueError("invalid tracker address")
        result[url] = None
    return list(result)[:tracker_book.MAX_OWNER]


def parse_tracker_feed(raw: bytes) -> list[str]:
    if not isinstance(raw, bytes) or not 0 < len(raw) <= TRACKER_MAX_BYTES:
        raise ValueError("invalid tracker feed size")
    return _tracker_rows([line.strip() for line in raw.decode("utf-8-sig").splitlines() if line.strip()])


def fetch_tracker_feed(fetch) -> list[str] | None:
    """One logical source; stop after the first valid upstream mirror."""
    for url in TRACKER_FEEDS:
        try:
            return parse_tracker_feed(fetch(url, TRACKER_MAX_BYTES))
        except Exception:  # noqa: BLE001 - a bad mirror must not erase last-good state
            continue
    return None


def run(fetch, *, path: Path | None = None, clock=time.time) -> None:
    """One bounded pass. A failed request keeps the last good releases and notice."""
    store, now = _state(path), clock()
    switches = Features().read()
    found: dict = {}

    def ask(url):
        raw = fetch(url, MAX_BYTES)
        if not isinstance(raw, bytes) or len(raw) > MAX_BYTES:
            raise ValueError("oversized reply")
        return raw

    sources = {}
    for name, url in (SOURCES.items() if switches["health"] else ()):
        try:
            ask(url)
            sources[name] = True
        except Exception:  # noqa: BLE001 - any failure is the status being measured
            sources[name] = False
    for key, switch, url, parse in (("releases", "new_releases", releases_url(now), parse_releases),
                                    ("upstream", "health", UPSTREAM_URL, parse_upstream)):
        if not switches[switch]:
            continue
        try:
            found[key] = parse(ask(url))
            ok = True
        except Exception:  # noqa: BLE001 - keep the last good value
            ok = False
        sources["Wikidata new releases" if key == "releases" else "fetch-movies commits"] = ok
    if switches["health"]:
        trackers = fetch_tracker_feed(fetch)
        sources["ngosang public trackers"] = trackers is not None
        if trackers is not None:
            found.update(upstream_trackers=trackers, tracker_checked=now)
    store.update(lambda data: data.update(found, sources=sources, checked=now))


def snapshot(path: Path | None = None) -> dict:
    data = _state(path).read()
    try:
        trackers = _tracker_rows(data.get("upstream_trackers", []))
    except ValueError:
        trackers = []
    return {"checked": data.get("checked", 0), "sources": data.get("sources", {}),
            "releases": data.get("releases", []), "upstream": data.get("upstream"),
            "upstream_trackers": trackers, "tracker_checked": data.get("tracker_checked", 0) if trackers else 0}


_LOCK = threading.Lock()


def refresh_in_background(fetch, *, path: Path | None = None, clock=time.time) -> bool:
    """Start at most one check a day; the attempt is stamped first so failures wait too."""
    store, now = _state(path), clock()
    last = store.read().get("attempt", 0)
    switches = Features().read()
    if (not (switches["health"] or switches["new_releases"]) or (type(last) in (int, float) and 0 <= now - last < DAY)
            or not _LOCK.acquire(blocking=False)):
        return False
    try:
        store.update(lambda data: data.__setitem__("attempt", now))
        runtime = task_runtime.shared()
        future = runtime.submit("network", runtime.scope(deadline=120.0),
                                lambda _scope: run(fetch, path=path, clock=clock))
    except BaseException:  # noqa: BLE001 - release the admission lock, then re-raise
        _LOCK.release()
        raise
    if future is None:
        _LOCK.release()
        return False
    future.add_done_callback(lambda _: _LOCK.release())
    return True
