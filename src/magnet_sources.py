"""Bounded health history for reviewed magnet search sources; never a URL trust store."""
from __future__ import annotations

import math
from pathlib import Path
import time
from urllib.parse import urlsplit

import magnet_provider_defs
import paths
import tracker_book
from store import Store
from magnet_settings_view import panel_html as panel_html, settings_script as settings_script

# Adapter identities survive a reviewed origin change. Never use a URL read
# from this file for a fetch. No search terms, guest identities or media names.
ORIGINS = magnet_provider_defs.origins()
MAX_FAILURES = 8
MAX_HISTORY = 8
MAX_BACKOFF = 900


def _timestamp(value) -> float:
    if type(value) not in (int, float):
        return 0.0
    try:
        value = float(value)
    except OverflowError:
        return 0.0
    return value if math.isfinite(value) and value >= 0 else 0.0


def _row(value: object, origin: str) -> dict:
    old = value if isinstance(value, dict) else {}
    history = old.get("previous_origins")
    history = [v for v in history[-MAX_HISTORY:] if isinstance(v, str) and len(v) <= 256] if isinstance(history, list) else []
    previous = old.get("origin")
    if previous != origin:
        if isinstance(previous, str) and len(previous) <= 256:
            history = [v for v in history if v != previous] + [previous]
        old = {}  # old endpoint health never suppresses a newly reviewed origin
    failures = old.get("failures", 0)
    failures = min(MAX_FAILURES, max(0, failures)) if type(failures) is int else 0
    return {"origin": origin, "previous_origins": history[-MAX_HISTORY:],
            "last_attempt": _timestamp(old.get("last_attempt")),
            "last_success": _timestamp(old.get("last_success")),
            "last_failure": _timestamp(old.get("last_failure")),
            "failures": failures}


class Registry:
    """Advisory provider health; persistent history must never establish trust."""

    def __init__(self, path: Path | None = None, *, clock=time.time):
        self.store = Store(path if path is not None else paths.state_dir() / "magnet-sources.json")
        self.clock = clock

    def ready(self, provider: str) -> bool:
        origin = ORIGINS[provider]
        row = _row(self.store.read().get(provider), origin)
        failures = row["failures"]
        if not failures:
            return True
        delay = min(MAX_BACKOFF, 30 * 2**(failures - 1))
        elapsed = self.clock() - row["last_failure"]
        # A wall-clock reset must not disable a source indefinitely.
        return elapsed < 0 or elapsed >= delay

    def record(self, provider: str, *, success: bool) -> bool:
        origin = ORIGINS[provider]
        now = _timestamp(self.clock())

        def update(data):
            row = _row(data.get(provider), origin)
            row["last_attempt"] = now
            if success:
                row["last_success"] = now
                row["failures"] = 0
            else:
                row["last_failure"] = now
                row["failures"] = min(MAX_FAILURES, row["failures"] + 1)
            data[provider] = row

        return self.store.update(update)


# Owner configuration is distinct from advisory provider health. Only reviewed
# catalogue IDs are enabled here; user tracker URLs never become search URLs.
MAX_TRACKERS = 32
SETTINGS_MAX_BODY = 32 * 1024  # 32 trackers of 256 bytes and 24 search links of 572, plus JSON
MAX_RESULTS = 50
# Operator publishes this public endpoint; also present in ngosang's HTTPS list
# on 2026-12-02. Availability is not a qualification or an observed seed count.
# https://open.ftorrent.com/ and https://ngosang.github.io/trackerslist/
# Bundled HTTPS bootstrap subset from the published trackers_all_https.txt
# (ngosang/trackerslist, 2026-12-05). These are announce endpoints, not
# searchable catalogues or a promise of reachability. Owner choices survive.
RECOMMENDED_TRACKERS = (
    "https://open.ftorrent.com/announce",
    "https://tracker.aburaya.live/announce",
    "https://track3r.site/announce",
    "https://tracker.pmman.tech/announce",
    "https://tracker.nekomi.cn/announce",
    "https://004430.xyz/announce",
    "https://tracker.7471.top/announce",
    "https://tracker.zhuqiy.com/announce",
)
DEFAULT_POLICY = {**magnet_provider_defs.defaults(), "dht": True,
                  "result_limit": MAX_RESULTS, "trackers": list(RECOMMENDED_TRACKERS)}
# The exact key set shipped before the reviewed book catalogue joined the
# fan-out (#7985): a stored policy with this set gains the new default instead
# of silently discarding the owner's tracker choices.
_SHIPPED_POLICY_KEYS = frozenset(("archive", "webtorrent", "dht", "result_limit", "trackers"))


def validate_policy(value: object) -> dict:
    """Validate owner settings without network or DNS lookups."""
    if not isinstance(value, dict) or set(value) != set(DEFAULT_POLICY):
        raise ValueError("Supply all magnet discovery settings.")
    for key in (*magnet_provider_defs.defaults(), "dht"):
        if type(value[key]) is not bool:
            raise ValueError("Catalogue and DHT settings must be on or off.")
    limit = value["result_limit"]
    if type(limit) is not int or not 1 <= limit <= MAX_RESULTS:
        raise ValueError(f"Result limit must be between 1 and {MAX_RESULTS}.")
    raw = value["trackers"]
    if not isinstance(raw, list) or len(raw) > MAX_TRACKERS:
        raise ValueError("Supply no more than 32 owner-entered announce trackers.")
    trackers = []
    for item in raw:
        canon = tracker_book.canonical(item)
        if canon is None:
            raise ValueError("Use public http, https or udp tracker announce URLs without credentials or parameters.")
        if canon not in trackers:
            trackers.append(canon)
    if not value["dht"] and not trackers:
        raise ValueError("Keep DHT on or configure at least one tracker.")
    return {**value, "trackers": trackers}


class Policy:
    def __init__(self, path: Path | None = None):
        self.store = Store(path if path is not None else paths.state_dir() / "magnet-discovery.json")

    def read(self) -> dict:
        raw = self.store.read()
        if isinstance(raw, dict) and set(raw) == _SHIPPED_POLICY_KEYS:
            raw = {**raw, "archive_texts": True}
        try:
            return validate_policy(raw)
        except ValueError:
            return {**DEFAULT_POLICY, "trackers": list(RECOMMENDED_TRACKERS)}

    def save(self, value: object) -> dict:
        clean = validate_policy(value)
        if not self.store.write(clean):
            raise OSError("Could not save magnet discovery settings.")
        return clean


# Owner search links: the host's browser opens them; this process never fetches one.
MAX_SEARCH_LINKS = 24
MAX_LINK_NAME = 60
MAX_LINK_URL = 512
# Open and lawful catalogues only, all ticked (owner, #9139). Each form was read on 2026-12-24 from the
# operator's own help page or search form.
_ARCHIVE_SEARCH = "https://www.archive.org/search.php?query={query}"
DEFAULT_SEARCH_LINKS = (
    ("Internet Archive", _ARCHIVE_SEARCH),
    ("Internet Archive feature films", _ARCHIVE_SEARCH + "%20AND%20collection%3Afeature_films"),
    ("Prelinger Archives films", _ARCHIVE_SEARCH + "%20AND%20collection%3Aprelinger"),
    ("Live Music Archive", _ARCHIVE_SEARCH + "%20AND%20collection%3Aetree"),
    ("LibriVox audiobooks", _ARCHIVE_SEARCH + "%20AND%20collection%3Alibrivoxaudio"),
    ("Academic Torrents", "https://academictorrents.com/browse.php?search={query}"),
    ("LinuxTracker", "https://linuxtracker.org/torrents/?q={query}"),
    ("FOSS Torrents", "https://fosstorrents.com/search/?query={query}"),
)


def _search_url(value: object) -> str:
    """An http(s) template with ``{query}`` after the host and no credentials."""
    bad = ValueError("Use an http or https search link containing {query} after the site name, "
                     "without credentials or spaces.")
    if (not isinstance(value, str) or not 1 <= len(value) <= MAX_LINK_URL
            or any(not 32 < ord(c) < 127 for c in value) or "\\" in value):
        raise bad
    try:
        url = urlsplit(value)
        url.port  # noqa: B018 - raises for a malformed port
    except ValueError:
        raise bad from None
    rest = value.replace("{query}", "")
    if (url.scheme not in ("http", "https") or not url.hostname or any(c in url.netloc for c in "@{}%")
            or "{query}" not in value or "{" in rest or "}" in rest):
        raise bad
    return value


def validate_search_links(value: object) -> list[dict]:
    if not isinstance(value, list) or len(value) > MAX_SEARCH_LINKS:
        raise ValueError(f"Supply no more than {MAX_SEARCH_LINKS} torrent search links.")
    clean: dict[str, dict] = {}
    for item in value:
        if not isinstance(item, dict) or set(item) != {"name", "url", "on"} or type(item["on"]) is not bool:
            raise ValueError("Each torrent search link needs a name, a link and a tick box.")
        name = item["name"].strip() if isinstance(item["name"], str) else ""
        if not 1 <= len(name) <= MAX_LINK_NAME or not name.isprintable():
            raise ValueError(f"Name each torrent search link in 1 to {MAX_LINK_NAME} characters.")
        url = _search_url(item["url"])
        clean.setdefault(url, {"name": name, "url": url, "on": item["on"]})
    return list(clean.values())


class SearchLinks:
    """The host's link list, kept apart from the discovery policy so neither can reset the other."""

    def __init__(self, path: Path | None = None):
        self.store = Store(path if path is not None else paths.state_dir() / "torrent-search-links.json")

    def read(self) -> list[dict]:
        """A saved list is authoritative (removed rows stay removed); otherwise the pre-fill."""
        try:
            return validate_search_links(self.store.read().get("links"))
        except ValueError:
            return [{"name": name, "url": url, "on": True} for name, url in DEFAULT_SEARCH_LINKS]

    def save(self, value: list[dict]) -> bool:
        return self.store.write({"links": value})


def shared_snapshot() -> dict:
    """What anyone who may search sees: the ticked links only. Editing stays with the host."""
    return {"search_links": [link for link in SearchLinks().read() if link["on"]]}


def tracker_catalogue(*groups) -> list[str]:
    """Every tracker the host can tick: bundled observations, then the harvested book."""
    found = (tracker_book.canonical(url) for group in
             (*groups, RECOMMENDED_TRACKERS, tracker_book.BOOTSTRAP_TRACKERS) for url in group)
    return list(dict.fromkeys(url for url in found if url))


def save_settings(body: object, *, policy: Policy | None = None, book=None,
                  links: SearchLinks | None = None) -> dict:
    """Validate host settings, then commit tracker preferences together (#2143).

    The two files are not one crash-atomic record. A refused book write or
    late validation failure restores the preceding catalogue policy when possible.
    """
    if not isinstance(body, dict):
        raise ValueError("Supply all magnet discovery settings.")
    body = dict(body)
    harvested = body.pop("use_harvested_trackers", None)
    if harvested is not None and type(harvested) is not bool:
        raise ValueError("Harvested trackers must be on or off.")
    lists = body.pop("tracker_lists", None)
    search_links = body.pop("search_links", None)
    if search_links is not None:
        search_links = validate_search_links(search_links)
    clean = validate_policy(body)
    policy = policy if policy is not None else Policy()
    book = book if book is not None else tracker_book.Book()
    if lists is not None:
        chosen = book.chosen_sources()
        if (not isinstance(lists, dict) or not lists or set(lists) - set(tracker_book.SOURCES)
                or any(type(v) is not bool for v in lists.values())
                or all(not lists.get(n, n in chosen) for n in tracker_book.SOURCES)):
            raise ValueError("Choose tracker lists from the published names, with at least one on.")
    previous = policy.read()
    policy.save(clean)
    try:
        if lists is not None:
            if not book.set_sources(lists, enabled=harvested):
                raise OSError("Could not save the tracker list choice.")
        elif harvested is not None and not book.set_enabled(harvested):
            raise OSError("Could not save magnet discovery settings.")
    except (OSError, ValueError) as exc:
        if not policy.store.write(previous):
            raise OSError("Could not save or restore magnet discovery settings.") from exc
        raise
    if search_links is not None and not (links if links is not None else SearchLinks()).save(search_links):
        if not policy.store.write(previous):
            raise OSError("Could not save or restore magnet discovery settings.")
        raise OSError("Could not save the torrent search links.")
    return clean


def tracker_options(policy: dict, harvested=()) -> list[str]:
    """Owner trackers first, then ``harvested`` in priority order; worker must be qualified."""
    clean = validate_policy(policy)
    trackers = list(clean["trackers"])
    for url in harvested:
        if len(trackers) >= tracker_book.MAX_ACTIVE:
            break
        if tracker_book.canonical(url) == url and url not in trackers:
            trackers.append(url)
    options = ["--enable-dht=" + ("true" if clean["dht"] else "false")]
    if trackers:
        options += ["--bt-tracker=" + ",".join(trackers),
                    "--bt-tracker-connect-timeout=10", "--bt-tracker-timeout=15"]
    return options


def settings_snapshot() -> dict:
    registry = Registry()
    rows = registry.store.read()
    health = {}
    for provider, origin in ORIGINS.items():
        row = _row(rows.get(provider), origin)
        health[provider] = {"origin": origin, "last_success": row["last_success"],
                            "last_failure": row["last_failure"], "failures": row["failures"],
                            "ready": registry.ready(provider)}
    policy, book = Policy().read(), tracker_book.Book().snapshot()
    return {"policy": policy, "health": health,
            "search_links": SearchLinks().read(), "search_link_limit": MAX_SEARCH_LINKS,
            "tracker_catalogue": tracker_catalogue(policy["trackers"],
                                                   [row["url"] for row in book["entries"]]),
            "defaults": {**DEFAULT_POLICY, "trackers": list(RECOMMENDED_TRACKERS)},
            "tracker_limit": MAX_TRACKERS, "tracker_book": book}
