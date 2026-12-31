"""Stremio-protocol addons: the host's installed list and the pure protocol (#9462).

An addon is a manifest address the host pasted. Find asks catalogue addons which
title a search names, then asks stream addons for that title's torrents. No source
is listed in this repository: Cinemeta, Stremio's own metadata addon, is the only
pre-installed entry and it serves no streams.

Nothing here opens a connection: callers pass ``fetch(url, limit) -> bytes``. An
address can carry its owner's own key, so it is host-only and never sent to guests.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import threading
import time
from urllib.parse import quote, urlsplit

import find_query
import find_schema
import paths
from store import Store
import tracker_book

MAX_ADDONS = 16
MAX_URL = 2048
MAX_MANIFEST_BYTES = 256 * 1024
MAX_CATALOG_BYTES = 1024 * 1024
MAX_STREAM_BYTES = 2 * 1024 * 1024
MAX_META_BYTES = 2 * 1024 * 1024
MAX_EPISODES = 1500       # one show's episode list; a longer one keeps its latest
MAX_GUIDES = 64
MAX_TITLES = 3            # works one search follows from catalogue to streams
MAX_ROWS = 100            # stream rows one search returns
MAX_STREAM_TRACKERS = 20  # announce addresses kept from one stream
MAX_HINTS = 512           # torrents whose stream hints are remembered
_SUFFIX = "/manifest.json"
_PRIVATE = (".local", ".localhost", ".internal", ".lan", ".home", ".onion", ".i2p")
_TYPE = re.compile(r"[a-z][a-z0-9_-]{0,31}\Z")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}\Z")
_EPISODE = re.compile(r"\b(?:s(\d{1,2})\s?e(\d{1,3})|(\d{1,2})x(\d{2,3}))\b", re.I)
_DATED = re.compile(r"(\S.*?)\s*\(((?:19|20)\d\d)\)")   # "Title (2008)", as Find itself writes a film
_IMDB = re.compile(r"\btt\d{5,10}\b")
_SEEDS = re.compile(r"\N{BUST IN SILHOUETTE}\s*(\d{1,7})\b")
_SIZE = re.compile(r"\N{FLOPPY DISK}\s*(\d{1,5}(?:\.\d{1,2})?)\s*([KMGT])i?B\b", re.I)
_UNITS = {"K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}
_KINDS = {"movie": "film", "series": "show"}

CINEMETA = "https://v3-cinemeta.strem.io/manifest.json"
# What Cinemeta's manifest declared on 2026-12-26, so a fresh install can search
# before any manifest is fetched. It lists titles only; it has no stream resource.
_CINEMETA = {"url": CINEMETA, "on": True, "manifest": {
    "id": "com.linvo.cinemeta", "name": "Cinemeta", "version": "3.0.14",
    "search": [["movie", "top"], ["series", "top"]], "stream": None}}


def transport(value: object) -> str:
    """The https manifest address for a pasted ``https://`` or ``stremio://`` link."""
    bad = ValueError("Paste the addon's manifest address: it starts with https:// or stremio:// "
                     "and ends with /manifest.json.")
    if not isinstance(value, str):
        raise bad
    text = value.strip()
    if text[:10].casefold() == "stremio://":
        text = "https://" + text[10:]
    if not 1 <= len(text) <= MAX_URL or any(not 32 < ord(c) < 127 for c in text) or "\\" in text:
        raise bad
    try:
        url = urlsplit(text)
        port = url.port
    except ValueError:
        raise bad from None
    host = (url.hostname or "").casefold()
    if (url.scheme != "https" or "@" in url.netloc or url.query or url.fragment
            or port not in (None, 443) or not url.path.endswith(_SUFFIX)):
        raise bad
    try:
        public = ipaddress.ip_address(host).is_global
    except ValueError:
        public = "." in host.strip(".") and not host.endswith(_PRIVATE)
    if not public:
        raise ValueError("That address is not on the public internet, so it cannot be used.")
    return f"https://{url.netloc.casefold()}{url.path}"


def _base(url: str) -> str:
    return url[:-len(_SUFFIX)]


def catalog_url(url: str, kind: str, catalog: str, text: str) -> str:
    return f"{_base(url)}/catalog/{quote(kind, safe='')}/{quote(catalog, safe='')}/search={quote(text, safe='')}.json"


def meta_url(url: str, kind: str, ident: str) -> str:
    return f"{_base(url)}/meta/{quote(kind, safe='')}/{quote(ident, safe='')}.json"


def stream_url(url: str, kind: str, video: str) -> str:
    return f"{_base(url)}/stream/{quote(kind, safe='')}/{quote(video, safe='')}.json"


def _label(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in " ".join(value.split()) if ch.isprintable())[:limit].strip()


def _strings(value: object, pattern: re.Pattern | None = None, limit: int = 32) -> list[str]:
    if not isinstance(value, list):
        return []
    return [v for v in value[:limit] if isinstance(v, str) and (pattern is None or pattern.fullmatch(v))]


def _searchable(catalog: object) -> list[str] | None:
    """``[type, id]`` of a catalogue that answers a plain title search."""
    if not isinstance(catalog, dict):
        return None
    kind, ident = catalog.get("type"), catalog.get("id")
    if not (isinstance(kind, str) and _TYPE.fullmatch(kind) and isinstance(ident, str) and _ID.fullmatch(ident)):
        return None
    extra = [e for e in catalog.get("extra") or [] if isinstance(e, dict)] if isinstance(catalog.get("extra"), list) else []
    # A malformed name must not crash manifest parsing or accidentally admit a
    # catalogue with unknown required parameters.
    if any(not isinstance(e.get("name"), str) for e in extra):
        return None
    supported = {e["name"] for e in extra} | set(_strings(catalog.get("extraSupported")))
    required = {e["name"] for e in extra if e.get("isRequired") is True} | set(_strings(catalog.get("extraRequired")))
    return [kind, ident] if "search" in supported and required <= {"search"} else None


def parse_manifest(raw: bytes) -> dict:
    """The few manifest facts Find needs; anything malformed refuses the addon."""
    bad = ValueError("That address did not answer with a Stremio addon manifest.")
    try:
        doc = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_MANIFEST_BYTES else None
    except (ValueError, RecursionError):
        raise bad from None
    if not isinstance(doc, dict):
        raise bad
    ident, name = _label(doc.get("id"), 120), _label(doc.get("name"), 60)
    if not ident or not name or not isinstance(doc.get("resources"), list):
        raise bad
    types, prefixes = _strings(doc.get("types"), _TYPE), _strings(doc.get("idPrefixes"))
    stream = None
    for resource in doc["resources"][:32]:
        if resource == "stream":
            stream = {"types": types, "prefixes": prefixes}
        elif isinstance(resource, dict) and resource.get("name") == "stream":
            stream = {"types": _strings(resource.get("types"), _TYPE) or types,
                      "prefixes": _strings(resource.get("idPrefixes")) if "idPrefixes" in resource else prefixes}
    if stream is not None:
        stream["prefixes"] = [p for p in stream["prefixes"] if 1 <= len(p) <= 32 and p.isprintable()]
    catalogs = doc.get("catalogs") if isinstance(doc.get("catalogs"), list) else []
    search = [found for found in map(_searchable, catalogs[:64]) if found][:8]
    if stream is None and not search:
        raise ValueError(f"{name} has no title search and no streams, so Find cannot use it.")
    return {"id": ident, "name": name, "version": _label(doc.get("version"), 32),
            "search": search, "stream": stream}


def _stored(value: object) -> list[dict]:
    """A saved list exactly as it must be; one bad entry refuses the file."""
    if not isinstance(value, list) or len(value) > MAX_ADDONS:
        raise ValueError("bad addon list")
    clean: dict[str, dict] = {}
    for item in value:
        if not isinstance(item, dict) or set(item) != {"url", "on", "manifest"} or type(item["on"]) is not bool:
            raise ValueError("bad addon entry")
        url, manifest = item["url"], item["manifest"]
        if transport(url) != url or not isinstance(manifest, dict):
            raise ValueError("bad addon entry")
        stream = manifest.get("stream")
        if stream is not None:
            stream = {"types": _strings(stream.get("types"), _TYPE), "prefixes": _strings(stream.get("prefixes"))}
        search = [pair for pair in manifest.get("search") or []
                  if isinstance(pair, list) and len(pair) == 2
                  and isinstance(pair[0], str) and isinstance(pair[1], str)
                  and _TYPE.fullmatch(pair[0]) and _ID.fullmatch(pair[1])]
        name = _label(manifest.get("name"), 60)
        if not name or (stream is None and not search):
            raise ValueError("bad addon entry")
        clean[url] = {"url": url, "on": item["on"], "manifest": {
            "id": _label(manifest.get("id"), 120), "name": name,
            "version": _label(manifest.get("version"), 32), "search": search[:8], "stream": stream}}
    return list(clean.values())


class Registry:
    """The host's installed addons. A saved list is authoritative, even when empty."""

    def __init__(self, path: Path | None = None):
        self.store = Store(path if path is not None else paths.state_dir() / "stremio-addons.json")

    def read(self) -> list[dict]:
        try:
            return _stored(self.store.read().get("addons"))
        except (ValueError, AttributeError, TypeError):
            return [json.loads(json.dumps(_CINEMETA))]

    def active(self) -> list[dict]:
        return [addon for addon in self.read() if addon["on"]]

    def _save(self, addons: list[dict]) -> list[dict]:
        if not self.store.write({"addons": addons}):
            raise OSError("Could not save the addon list.")
        return addons

    def install(self, url: str, manifest: dict) -> list[dict]:
        addons = [addon for addon in self.read() if addon["url"] != url]
        if len(addons) >= MAX_ADDONS:
            raise ValueError(f"Remove an addon first: {MAX_ADDONS} is the most that can be installed.")
        return self._save([*addons, {"url": url, "on": True, "manifest": manifest}])

    def remove(self, url: str) -> list[dict]:
        return self._save([addon for addon in self.read() if addon["url"] != url])

    def switch(self, url: str, on: bool) -> list[dict]:
        return self._save([{**addon, "on": on} if addon["url"] == url else addon for addon in self.read()])


def test(url: str, fetch_manifest, registry: Registry) -> dict:
    """Ask an installed addon for its manifest again; a good answer refreshes what is kept."""
    name = next((a["manifest"]["name"] for a in registry.read() if a["url"] == url), None)
    if name is None:
        raise ValueError("That addon is not installed.")
    try:
        manifest = parse_manifest(fetch_manifest(url))
    except (OSError, ValueError) as exc:
        return {"url": url, "ok": False, "message": f"{name} did not pass the manifest check: {exc}"}
    registry._save([{**a, "manifest": manifest} if a["url"] == url else a for a in registry.read()])
    does = " and ".join(filter(None, ("names titles" if manifest["search"] else "",
                                      "lists torrents" if manifest["stream"] is not None else "")))
    return {"url": url, "ok": True, "message": f"{manifest['name']} passed the manifest check. It says it {does}. No search was run."}


def _worded(fetch_manifest):
    """A system error names files on this computer, and the reply is shown in a browser."""
    def fetch(url: str) -> bytes:
        try:
            return fetch_manifest(url)
        except OSError as exc:
            if type(exc) is OSError and exc.errno is None:
                raise  # already worded for the host
            raise OSError("That addon could not be fetched on this computer. Try again shortly.") from exc
    return fetch


def change(body: object, fetch_manifest, registry: Registry | None = None) -> dict | None:
    """Apply one host action: install, remove, switch or test. ``fetch_manifest(url) -> bytes``."""
    registry, fetch_manifest = registry or Registry(), _worded(fetch_manifest)
    if not isinstance(body, dict) or body.get("action") not in ("install", "remove", "switch", "test"):
        raise ValueError("Choose to install, remove, switch or test an addon.")
    url = transport(body.get("url"))
    if body["action"] == "test":
        return test(url, fetch_manifest, registry)
    if body["action"] == "install":
        registry.install(url, parse_manifest(fetch_manifest(url)))
    elif body["action"] == "remove":
        registry.remove(url)
    elif type(body.get("on")) is not bool:
        raise ValueError("An addon is either on or off.")
    else:
        registry.switch(url, body["on"])
    forget_hints()


def snapshot(registry: Registry | None = None) -> dict:
    """Host settings view. Holds addresses, so it is never part of a guest reply."""
    addons = (registry or Registry()).read()
    return {"limit": MAX_ADDONS, "addons": [
        {"url": a["url"], "host": urlsplit(a["url"]).hostname, "name": a["manifest"]["name"],
         "version": a["manifest"]["version"], "on": a["on"],
         "titles": bool(a["manifest"]["search"]), "streams": a["manifest"]["stream"] is not None}
        for a in addons]}


def signature(addons: list[dict]) -> str:
    """Cache identity for the ordered active addons and their capabilities."""
    payload = json.dumps(addons, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Title:
    id: str
    type: str
    name: str
    year: str = ""

    @property
    def label(self) -> str:
        return f"{self.name} ({self.year})" if self.year else self.name


def parse_titles(raw: bytes, kind: str) -> list[Title]:
    try:
        metas = json.loads(raw.decode("utf-8")).get("metas")
    except (ValueError, AttributeError, RecursionError):
        raise ValueError("The addon's title answer could not be read.") from None
    if not isinstance(metas, list):
        raise ValueError("The addon's title answer could not be read.")
    found = []
    for meta in metas[:50]:
        if not isinstance(meta, dict):
            continue
        ident, name = meta.get("id"), _label(meta.get("name"), 200)
        if isinstance(ident, str) and _ID.fullmatch(ident) and name:
            year = re.match(r"(?:19|20)\d\d", str(meta.get("releaseInfo") or meta.get("year") or ""))
            found.append(Title(ident, kind, name, year.group() if year else ""))
    return found


def _stream_row(stream: object, title: Title, addon: str) -> tuple[dict, dict] | None:
    """One torrent stream as a Find row plus its private download hints."""
    if not isinstance(stream, dict):
        return None
    digest = find_schema.canonical_infohash(stream.get("infoHash"))
    if digest is None:
        return None   # a direct, YouTube or external stream: not a magnet
    hints = stream.get("behaviorHints") if isinstance(stream.get("behaviorHints"), dict) else {}
    text = next((v for v in (stream.get("description"), stream.get("title")) if isinstance(v, str) and v.strip()), "")
    filename = _label(hints.get("filename"), 200)
    release = _label(text.splitlines()[0] if text else "", 200) or filename or title.label
    size = hints.get("videoSize")
    if type(size) is not int or not 0 < size < 2**50:
        found = _SIZE.search(text)
        size = int(float(found.group(1)) * _UNITS[found.group(2).upper()]) if found else None
    seeds = _SEEDS.search(text)
    suffix = Path(filename or release).suffix[1:]
    index = stream.get("fileIdx")
    trackers = []
    for source in _strings(stream.get("sources"), limit=200):
        canon = tracker_book.canonical(source[8:]) if source.startswith("tracker:") else None
        if canon and canon not in trackers and len(trackers) < MAX_STREAM_TRACKERS:
            trackers.append(canon)
    row = {"id": digest, "title": release, "kind": _KINDS.get(title.type, find_schema.UNKNOWN_KIND),
           "work": title.label, "source": addon, "addon": True, "size": size,
           "format": suffix.upper() if suffix.isalnum() and 2 <= len(suffix) <= 4 else None,
           # Seed honesty (find_schema): a count the addon reports is not a measured one, so it is
           # never ``seeders``. It orders the rows and is shown apart, labelled as the addon's own.
           "seeders": None, "seed_provenance": "provider" if seeds else "unknown",
           **({"reported_seeders": int(seeds.group(1))} if seeds else {})}
    return row, {"trackers": tuple(trackers), "reported": int(seeds.group(1)) if seeds else 0,
                 "file": index if type(index) is int and 0 <= index < 100000 else None}


def parse_streams(raw: bytes, title: Title, addon: str) -> list[tuple[dict, dict]]:
    try:
        streams = json.loads(raw.decode("utf-8")).get("streams")
    except (ValueError, AttributeError, RecursionError):
        raise ValueError("The addon's stream answer could not be read.") from None
    if not isinstance(streams, list):
        raise ValueError("The addon's stream answer could not be read.")
    rows = map(lambda stream: _stream_row(stream, title, addon), streams[:500])
    return [row for row in rows if row is not None]


def episode(text: str) -> tuple[str, int, int] | None:
    """``("the title", season, episode)`` when a search names one episode."""
    found = _EPISODE.search(text)
    if not found:
        return None
    season, number = (int(v) for v in found.groups() if v is not None)
    return " ".join((text[:found.start()] + " " + text[found.end():]).split()), season, number


def parse_episodes(raw: bytes, now: float | None = None) -> dict | None:
    """A show's released episodes by season, specials last; None when it lists none."""
    try:
        meta = json.loads(raw.decode("utf-8")).get("meta")
        videos, name = meta.get("videos"), _label(meta.get("name"), 150)
    except (ValueError, AttributeError, RecursionError):
        raise ValueError("The addon's episode answer could not be read.") from None
    today = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now))
    seasons: dict[int, dict[int, str]] = {}
    for video in videos[-MAX_EPISODES:] if isinstance(videos, list) else []:
        if not isinstance(video, dict):
            continue
        season, number = video.get("season"), video.get("episode", video.get("number"))
        released = video.get("released") or video.get("firstAired")
        # The same bounds a typed S01E02 has; an unreleased episode has nothing to find.
        if (type(season) is int and type(number) is int and 0 <= season < 100 and 0 < number < 1000
                and not (isinstance(released, str) and released[:19] > today)):
            seasons.setdefault(season, {})[number] = _label(video.get("name") or video.get("title"), 80)
    if not name or not seasons:
        return None
    return {"title": name, "seasons": [{"season": s, "episodes": [list(e) for e in sorted(seasons[s].items())]}
                                       for s in sorted(seasons, key=lambda s: (s == 0, s))]}


def _guide_key(text: str) -> str:
    named = episode(text)
    return " ".join(re.findall(r"[^\W_]+", (named[0] if named else text).casefold()))


def _learn_guide(text: str, title: Title, addons: list[dict], fetch, stopped) -> None:
    """Keep the episode list of the show a search named, from the first catalogue that has it."""
    for addon in addons:
        if stopped() or not any(kind == "series" for kind, _ in addon["manifest"]["search"]):
            continue
        try:
            guide = parse_episodes(fetch(meta_url(addon["url"], title.type, title.id), MAX_META_BYTES))
        except (OSError, ValueError):
            continue
        if guide:
            with _hints_lock:
                _guides[_guide_key(text)] = guide
                _guides.move_to_end(_guide_key(text))
                while len(_guides) > MAX_GUIDES:
                    _guides.popitem(last=False)
            return


def guide_for(text: str) -> dict | None:
    """The episode list for a search that named a show, and the episode it asked for."""
    with _hints_lock:
        guide = _guides.get(_guide_key(text))
    if guide is None:
        return None
    named = episode(text)
    return {**guide, "season": named[1] if named else 1, "episode": named[2] if named else 1}


def _serves(addon: dict, title: Title) -> bool:
    stream = addon["manifest"]["stream"]
    return (stream is not None and title.type in stream["types"]
            and (not stream["prefixes"] or title.id.startswith(tuple(stream["prefixes"]))))


def _sequential(jobs):
    return [job() for job in jobs]


class AddonRows(list):
    """Find rows whose ``coverage`` says how far the addons got; ``attempts`` counts requests, for the host only."""


def _titles(text: str, named, addons, fetch, at_once, stopped) -> tuple[list[Title], list[bool]]:
    """The works a search names, best title match first; and for each title lookup, whether it answered."""
    wanted = named[0] if named else text
    direct = _IMDB.search(text)
    if direct:
        return [Title(direct.group(), kind, direct.group())
                for kind in (("series",) if named else ("movie", "series"))], []
    # Catalogues match names and keep the year apart, so the year only chooses between editions (#10463).
    dated = _DATED.fullmatch(wanted.strip())
    wanted, year = dated.groups() if dated else (wanted, "")
    asks = [(addon, kind, catalog) for addon in addons for kind, catalog in addon["manifest"]["search"]
            if not named or kind == "series"]

    def ask(addon, kind, catalog):
        if stopped():
            return None
        try:
            return parse_titles(fetch(catalog_url(addon["url"], kind, catalog, wanted), MAX_CATALOG_BYTES), kind)
        except (OSError, ValueError):
            return None

    answers = at_once([lambda one=one: ask(*one) for one in asks])
    ranked, seen = [], set()
    for order, title in enumerate(t for answer in answers if answer for t in answer[:10]):
        if (title.type, title.id) not in seen:
            seen.add((title.type, title.id))
            ranked.append((-find_query.title_identity_rank(wanted, title.name), order, title))
    ranked.sort(key=lambda item: item[:2])
    exact = [title for rank, _, title in ranked if rank < 0]
    found = exact or [title for _, _, title in ranked]
    if year:
        found = [title for title in found if title.year == year] or found
    return found[:MAX_TITLES if exact else 1], [answer is not None for answer in answers]


def search(text: str, addons: list[dict], fetch, stopped=lambda: False, *, at_once=_sequential,
           on_answer=None) -> tuple[list[dict], bool]:
    """Find rows for a title search and whether every addon asked gave an answer.

    Stremio's own order: catalogue addons name the work, stream addons list its
    torrents. A show with no episode named is asked for its first episode, which is
    where season packs are listed too. ``on_answer`` gets copies of each stream
    addon's rows as it answers, on the asking thread and before they are merged.
    """
    named = episode(text)
    streamers = [addon for addon in addons if addon["manifest"]["stream"] is not None]
    if not streamers:
        return [], True
    titles, looked_up = _titles(text, named, addons, fetch, at_once, stopped)
    asks = []
    for title in titles:
        video = title.id
        if title.type == "series":
            video += ":%d:%d" % (named[1:] if named else (1, 1))
        asks += [(addon, title, video) for addon in streamers if _serves(addon, title)]

    def ask(addon, title, video):
        if stopped():
            return None
        try:
            found = parse_streams(fetch(stream_url(addon["url"], title.type, video), MAX_STREAM_BYTES),
                                  title, addon["manifest"]["name"])
        except (OSError, ValueError):
            return None
        if on_answer is not None and found:
            on_answer([row.copy() for row, _ in sorted(found, key=lambda item: -item[1]["reported"])])
        return found

    rows: dict[str, dict] = {}
    reported: dict[str, int] = {}
    show = next((title for title in titles if title.type == "series"), None)
    jobs = [lambda one=one: ask(*one) for one in asks]
    if show is not None and guide_for(text) is None:   # beside the streams, and never a failed search
        jobs.append(lambda: _learn_guide(text, show, addons, fetch, stopped))
    for answer in (answers := at_once(jobs)[:len(asks)]):
        for row, hints in answer or ():
            if row["id"] not in rows and len(rows) < MAX_ROWS:
                rows[row["id"]] = row
                reported[row["id"]] = hints.pop("reported")
                remember_hints(row["id"], hints)
    found = AddonRows(sorted(rows.values(), key=lambda row: -reported[row["id"]]))
    complete = all(looked_up) and None not in answers
    if complete:
        found.coverage = ("no_title_lookup" if not looked_up and not titles else "not_applicable" if not titles
                          else "no_torrent_lookup" if not asks else "searched" if found else "no_torrents")
    else:
        found.coverage = "partial" if any(a is not None for a in answers) or not asks and any(looked_up) else "incomplete"
    found.attempts = {"addons": len(addons), "title_lookups": len(looked_up), "title_answers": sum(looked_up),
                      "torrent_lookups": len(asks), "torrent_answers": sum(a is not None for a in answers)}
    return found, complete


_hints: OrderedDict[str, dict] = OrderedDict()
_guides: OrderedDict[str, dict] = OrderedDict()
_hints_lock = threading.Lock()


def remember_hints(infohash: str, hints: dict) -> None:
    with _hints_lock:
        _hints[infohash] = hints
        _hints.move_to_end(infohash)
        while len(_hints) > MAX_HINTS:
            _hints.popitem(last=False)


def hints_for(infohash: str) -> dict:
    """Trackers and file number an addon gave for a torrent it listed; advisory only."""
    with _hints_lock:
        return dict(_hints.get(infohash) or {"trackers": (), "file": None})


def forget_hints() -> None:
    with _hints_lock:
        _hints.clear()
        _guides.clear()
