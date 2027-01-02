"""The host's own torrent sites: a private list, a search across them, and how each is doing (#10479).

An entry is a Prowlarr with the sites found in it (``prowlarr``), or one Torznab address from
Jackett or a similar app. SmoothCast ships knowing none. Everyone who may search
sees what they list; the address, the key, the name and every link an indexer returns
stay on the host. ``torznab`` owns the protocol and its limits.
"""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import wait
from dataclasses import dataclass, field, replace
import functools
import hashlib
import hmac
import json
import os
from pathlib import Path
import queue
import re
import secrets
import stat
import threading
import time

import ipc_platform
import paths
import prowlarr
import stremio_addons
import task_runtime
import torznab
from cache_privacy import write_private_json_atomic
from torznab import Fault

MAX_INDEXERS = 8
MAX_NAME = 40
MAX_FILE = 1024 * 1024
MAX_SITES = 16             # asked in one search, over every entry; also the width of the "indexers" lane
CHECK_SECONDS = 10.0
FILE_SECONDS = 8.0            # the page gives a download request ten
MAX_TICKETS = 1024        # more than one search can name
TICKET = re.compile(r"file-[0-9a-f]{40}\Z")
BACKOFF, MAX_BACKOFF = 30, 900
# Outrunning our own time share once may be a slow query. Twice in a row is a
# failure, if each share was long enough to judge the indexer by.
OVERRUN_LIMIT, MIN_OVERRUN_SECONDS = 2, 1.5
_ACTIONS = {"save": {"id", "kind", "name", "address", "key"}, "test": {"id"}, "remove": {"id"},
            "switch": {"id", "on"}, "categories": {"id", "categories"}, "sites": {"id", "sites"}}
_WORDS = {
    "name": "No computer was found by that name. Check the spelling, or use the computer's number, "
            "such as http://192.168.1.20:9696.",
    "address": "That name does not lead where it should: an internet name must not lead into a home network, "
               "or a home or Tailscale name out of it. Use the computer's number instead, such as 192.168.1.20.",
    "connect": "Nothing answered at that address. Check that the computer it runs on is switched on and the app is "
               "running, then copy the address again.",
    "certificate": "The secure connection could not be trusted, so the key was not sent. On your home network "
                   "you can use http:// instead.",
    "slow": "The app did not answer in time. Try again; if it repeats, open the app and see whether it is busy.",
    "busy": "The app asked for a pause before the next request. Try again in a few minutes.",
    "key": "The app answered, but did not accept the API key. Copy the key again from the app and paste it here.",
    "missing": "The app answered, but it has no site at that address. Copy the site's own Torznab address.",
    "setup": "The app knows this site, but it is not set up there yet. Finish it in the app, then test again.",
    "moved": "That address points to a different one, which SmoothCast never follows. Enter that address instead.",
    "format": "Something answered, but not a torrent site. Copy the site's own Torznab address from the app.",
    "refused": "The app could not do what was asked. Open the app and check the site there.",
    "broken": "Something answered, but SmoothCast could not read it. If your browser shows https:// for the app, "
              "use https:// here too.",
}
_COPY = "Open Prowlarr in your browser and copy the whole address from the top of the window."
_PROWLARR = {
    "connect": "Nothing answered at that address. Check that the computer Prowlarr runs on is switched on and "
               "Prowlarr is running, then copy the address from the browser again. It usually ends in :9696.",
    "key": "Prowlarr answered, but did not accept the API key. In Prowlarr, open Settings, then General, copy "
           "the API Key again and paste it here.",
    "missing": "Something answered at that address, but it is not Prowlarr. " + _COPY,
    "format": "Something answered at that address, but it is not Prowlarr. " + _COPY,
    "moved": "Part of the address is missing or different. " + _COPY + " Include anything after the number, "
             "such as /prowlarr.",
    "no_sites": "Prowlarr answered, but no sites have been added in it yet. In Prowlarr, open Indexers, press "
                "Add Indexer and add a torrent site. Then try again here.",
    "usenet_only": "Prowlarr answered, but it only has Usenet sites, and SmoothCast can only use torrent sites. "
                   "In Prowlarr, open Indexers, press Add Indexer and add a torrent site. Then try again here.",
    "all_off": "Prowlarr answered, but its torrent sites are switched off there. In Prowlarr, open Indexers and "
               "switch one on. Then try again here.",
    "no_use": "Prowlarr answered, but none of its sites can be searched for films, TV, audio or books. In Prowlarr, "
              "open Indexers and add another torrent site. Then try again here.",
    "no_site": "Prowlarr answered, but the one site in that address is not a torrent site that is switched on. "
               "Paste Prowlarr's own address instead, and choose from all its sites.",
}
_THIS_COMPUTER = ("Nothing answered on this computer. Check that Prowlarr is running, then copy its address from the "
                  "browser again. It usually ends in :9696. If Prowlarr runs on another computer, localhost does not "
                  "reach it: use that computer's number instead, such as http://192.168.1.20:9696.")
_OTHER = "The app answered with a fault of its own. Open the app and check that it works there."


def words(kind: str, app: str = "other", address: torznab.Address | None = None) -> str:
    """Our own sentence for a failure and what to do next; a server's text is never repeated."""
    if app != "prowlarr":
        return _WORDS.get(kind, _OTHER)
    if kind == "connect" and address is not None and (
            address.host in ("localhost", "::1") or address.host.startswith("127.")):
        return _THIS_COMPUTER
    return _PROWLARR.get(kind) or _WORDS.get(kind, _OTHER).replace("The app", "Prowlarr").replace("the app", "Prowlarr")


# ---------------------------------------------------------------- the private list

@dataclass(frozen=True)
class Site:
    id: int            # Prowlarr's number for it; 0 for an entry that is itself one site
    name: str
    on: bool
    caps: dict


@dataclass(frozen=True)
class Indexer:
    id: str
    kind: str          # "prowlarr", or "other" for one Torznab address
    name: str
    address: torznab.Address
    key: str = field(repr=False)
    on: bool
    sites: tuple[Site, ...]
    categories: tuple[int, ...] = ()   # the host's choice; empty means everything offered

    @property
    def offered(self) -> list[int]:
        return [n for n in torznab.CATEGORIES if any(n in site.caps["categories"] for site in self.sites)]

    @property
    def asked_categories(self) -> list[int]:
        return [n for n in self.offered if not self.categories or n in self.categories]


@dataclass(frozen=True)
class Target:
    """One site to ask, with where and how."""
    entry: Indexer
    site: Site

    @property
    def id(self) -> str:   # for resting: each site of a Prowlarr rests on its own
        return self.entry.id if self.entry.kind == "other" else f"{self.entry.id}:{self.site.id}"

    @property
    def address(self) -> torznab.Address:
        base = self.entry.address
        return base if self.entry.kind == "other" else replace(base, path=f"{base.path}/{self.site.id}")

    @property
    def categories(self) -> list[int]:
        return [n for n in self.site.caps["categories"] if not self.entry.categories or n in self.entry.categories]


def targets(entries: list[Indexer]) -> list[Target]:
    """The sites a search asks: ticked, in an entry that is on, and offering a wanted category."""
    found = [Target(entry, site) for entry in entries if entry.on for site in entry.sites if site.on]
    found = [one for one in found if one.categories or not one.site.caps["categories"]]
    through = {_door(one) for one in found if one.entry.kind == "prowlarr"}   # one site saved on its own is not asked twice
    return [one for one in found if one.entry.kind == "prowlarr" or not one.entry.key or _door(one) not in through][:MAX_SITES]


def _door(one: Target) -> tuple:
    """Where a site is asked, whatever name its computer goes by: the same key is the same app."""
    return one.entry.key, one.address.port, one.address.path


def _in_use(entries: list[Indexer], apart: str = "") -> int:
    return sum(site.on for entry in entries if entry.on and entry.id != apart for site in entry.sites)


def _caps(value: dict) -> dict:
    modes, limit = value["modes"], value["limit"]
    if (not isinstance(modes, dict) or type(limit) is not int or not 1 <= limit <= torznab.MAX_ROWS
            or any(t not in torznab.MODES.values() or not isinstance(p, list) or not set(p) <= set(torznab.PARAMETERS)
                   for t, p in modes.items())
            or not isinstance(value["categories"], list) or not set(value["categories"]) <= set(torznab.CATEGORIES)):
        raise ValueError
    return {"app": torznab.label(value["app"], 40), "modes": modes, "categories": value["categories"], "limit": limit}


def _site(row: dict) -> Site:
    if set(row) != {"id", "name", "on", "caps"} or type(row["id"]) is not int or not 0 <= row["id"] < 10 ** 7 \
            or type(row["on"]) is not bool:
        raise ValueError
    return Site(row["id"], torznab.label(row["name"], 60), row["on"], _caps(row["caps"]))


def _entry(row: dict) -> Indexer:
    if (set(row) != {"id", "kind", "name", "address", "key", "on", "sites", "categories"} or type(row["on"]) is not bool
            or not isinstance(row["id"], str) or not re.fullmatch(r"[0-9a-f]{16}", row["id"])
            or row["kind"] not in ("prowlarr", "other") or not 1 <= len(row["sites"]) <= prowlarr.MAX_LISTED):
        raise ValueError
    sites, chosen = tuple(_site(one) for one in row["sites"]), tuple(row["categories"])
    if len({one.id for one in sites}) != len(sites) or not set(chosen) <= set(torznab.CATEGORIES):
        raise ValueError
    return Indexer(row["id"], row["kind"], _name(row["name"]), torznab.parse_address(row["address"]),
                   torznab.valid_key(row["key"]), row["on"], sites, chosen)


def _name(value: object) -> str:
    name = torznab.label(value, MAX_NAME + 1) if isinstance(value, str) else ""
    if not name or len(name) > MAX_NAME:
        raise ValueError(f"Give it a name of up to {MAX_NAME} characters.")
    return name


_registry_lock = threading.RLock()


class Registry:
    """The list on this computer, readable by this account only. It holds the keys."""

    def __init__(self, path: Path | None = None):
        self.path = path if path is not None else paths.state_dir() / "private-indexers" / "indexers.json"

    def read(self) -> list[Indexer]:
        """Missing is empty. Unsafe, damaged or unreadable raises ``OSError``: it is not an empty list."""
        try:
            raw = self._bytes()
            if raw is None:
                return []
            data = json.loads(raw.decode("utf-8"))
            if set(data) != {"schema", "indexers"} or data["schema"] != 1 or len(data["indexers"]) > MAX_INDEXERS:
                raise ValueError
            entries = [_entry(row) for row in data["indexers"]]
            if len({one.id for one in entries}) != len(entries):
                raise ValueError
            return entries
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            raise OSError("The private list of torrent sites on this computer could not be read.") from None

    def _bytes(self) -> bytes | None:
        if self.path.parent.is_symlink():
            raise OSError
        flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
        for _ in range(20):
            try:
                fd = os.open(self.path, flags)
            except FileNotFoundError:
                return None
            with os.fdopen(fd, "rb") as handle:
                found = os.fstat(handle.fileno())
                if not found.st_nlink:   # a save replaced it between open and stat: read the new one (#9887)
                    continue
                if not stat.S_ISREG(found.st_mode) or (os.name != "nt" and (
                        found.st_uid != ipc_platform.current_user() or stat.S_IMODE(found.st_mode) & 0o077
                        or found.st_nlink != 1)):
                    raise OSError
                raw = handle.read(MAX_FILE + 1)
                if len(raw) > MAX_FILE:
                    raise OSError
                return raw
        raise OSError

    def edit(self, change) -> list[Indexer]:
        """Read, change and save as one step."""
        with _registry_lock:
            entries = change(self.read())
            try:
                write_private_json_atomic(self.path, {"schema": 1, "indexers": [
                    {"id": e.id, "kind": e.kind, "name": e.name, "address": e.address.text, "key": e.key, "on": e.on,
                     "sites": [{"id": one.id, "name": one.name, "on": one.on, "caps": one.caps} for one in e.sites],
                     "categories": list(e.categories)} for e in entries]})
            except OSError:
                raise OSError("The private list of torrent sites on this computer could not be saved.") from None
            return entries

    def active(self) -> list[Indexer]:
        return [one for one in self.read() if one.on]


def signature(entries: list[Indexer]) -> str:
    """Cache identity of the sites in use. The key is not part of it."""
    return hashlib.sha256(json.dumps([[one.id, one.address.text, one.categories, one.site.caps] for one in targets(entries)],
                                     sort_keys=True).encode()).hexdigest()


# ---------------------------------------------------------------- how each one is doing

@dataclass(eq=False)
class _Request:
    indexer: str
    started: float
    given: float           # seconds it may take
    expired: bool = False


@dataclass
class _State:
    failures: int = 0
    overruns: int = 0
    until: float = 0.0     # left alone before this
    faulted: float = -1.0
    last: str = ""         # "ok" or the last failure's word
    running: set = field(default_factory=set)


class Health:
    """Rest a failing indexer. Every change to one indexer's state is one locked step.

    The search that waits, not only the request, reports a request that outran its
    time: a request stuck where it cannot notice (a name lookup) would otherwise never
    count (#9771). While it is stuck, that indexer is not asked again.
    """

    def __init__(self, clock=time.monotonic):
        self.clock, self._lock, self._states = clock, threading.Lock(), {}

    def begin(self, indexer: str, given: float, *, anyway: bool = False) -> _Request | None:
        """A request to make now, or None while the indexer rests. ``anyway`` is the host pressing Test."""
        with self._lock:
            state, now = self._states.setdefault(indexer, _State()), self.clock()
            if not anyway and (now < state.until or any(r.expired for r in state.running)):
                return None
            request = _Request(indexer, now, given)
            state.running.add(request)
            return request

    def finish(self, request: _Request | None, fault: Fault | None = None) -> None:
        with self._lock:
            state = self._states.get(request.indexer) if request is not None else None
            if state is None or request is None or request not in state.running:
                return   # removed or changed meanwhile
            state.running.discard(request)
            if request.expired or (fault is not None and fault.kind == "cancelled"):
                return   # already counted, or not the indexer's doing
            if fault is None:
                # An answer to an older request does not end a rest a newer one earned (#9931).
                if request.started >= state.faulted:
                    state.failures, state.overruns, state.until, state.last = 0, 0, 0.0, "ok"
            elif fault.kind == "slow":
                self._overran(state, request)
            else:
                self._failed(state, fault.kind, fault.retry_after)

    def expire(self, request: _Request | None) -> None:
        """The search stopped waiting for this request."""
        with self._lock:
            state = self._states.get(request.indexer) if request is not None else None
            if state is not None and request is not None and request in state.running and not request.expired:
                request.expired = True
                self._overran(state, request)

    def _overran(self, state: _State, request: _Request) -> None:
        if request.given < MIN_OVERRUN_SECONDS:
            return
        state.overruns, state.last = state.overruns + 1, "slow"
        if state.overruns >= OVERRUN_LIMIT:
            self._failed(state, "slow", 0)

    def _failed(self, state: _State, kind: str, retry_after: int) -> None:
        now = self.clock()
        state.failures = min(8, state.failures + 1)
        delay = max(min(MAX_BACKOFF, BACKOFF * 2 ** (state.failures - 1)), retry_after)
        # A later, shorter wait never cuts a longer one the server asked for (#9927).
        state.until, state.faulted, state.last = max(state.until, now + delay), now, kind

    def forget(self, indexer: str) -> None:
        with self._lock:
            for name in [one for one in self._states if one == indexer or one.startswith(indexer + ":")]:
                del self._states[name]

    def view(self, indexer: str) -> tuple[str, int]:
        """The last outcome and the seconds of rest left."""
        with self._lock:
            state = self._states.get(indexer)
            if state is None:
                return "", 0
            return state.last, max(0, int(state.until - self.clock() + 0.999))


HEALTH = Health()


def _bounded(work, seconds: float):
    """``work()`` on the indexer lane, waited for no longer than ``seconds``, whatever it is stuck in."""
    runtime = task_runtime.shared()
    scope = runtime.scope()
    answer: queue.SimpleQueue = queue.SimpleQueue()

    def run(_scope):
        try:
            answer.put((work(lambda: scope.revoked), None))
        except Fault as fault:
            answer.put((None, fault))
        except Exception:  # noqa: BLE001 - the caller words it; the text could hold a link
            answer.put((None, Fault("broken")))

    try:
        if runtime.submit("indexers", scope, run) is None:
            raise Fault("cancelled")
        try:
            value, fault = answer.get(timeout=seconds + 0.5)
        except queue.Empty:
            raise Fault("slow") from None
        if fault is not None:
            raise fault
        return value
    finally:
        scope.cancel()


# ---------------------------------------------------------------- searching

class IndexerRows(list):
    """Find rows, with ``coverage`` (one word) and ``report`` (how many were asked, answered and failed)."""
    coverage: str = "incomplete"
    report: dict
    complete: bool = False


_tickets: OrderedDict[str, dict] = OrderedDict()
_tickets_lock = threading.Lock()
_ticket_secret = secrets.token_bytes(32)


def _ticket(indexer: str, item: torznab.Item) -> str:
    """A name for a result that has only a .torrent link. The link itself stays here."""
    name = "file-" + hmac.new(_ticket_secret, f"{indexer}\n{item.guid or item.link}".encode(), hashlib.sha256).hexdigest()[:40]
    with _tickets_lock:
        held = _tickets.get(name)
        _tickets[name] = {"indexer": indexer, "link": item.link, "digest": held["digest"] if held else None,
                          "title": item.title, "size": item.size}
        _tickets.move_to_end(name)
        while len(_tickets) > MAX_TICKETS:
            _tickets.popitem(last=False)
    return name


def _row(indexer: str, item: torznab.Item) -> dict:
    if item.digest and item.trackers and not stremio_addons.hints_for(item.digest)["trackers"]:
        stremio_addons.remember_hints(item.digest, {"trackers": item.trackers, "file": None})
    suffix = item.title.rpartition(".")[2]
    return {"id": item.digest or _ticket(indexer, item), "title": item.title, "kind": item.kind,
            "source": "Indexer", "indexer": True, "size": item.size,
            "format": suffix.upper() if suffix.casefold() in ("mkv", "mp4", "avi", "mp3", "flac") else None,
            # A count the indexer reports is not a measured one, exactly as for addons.
            "seeders": None, "seed_provenance": "unknown" if item.seeders is None else "provider",
            **({} if item.seeders is None else {"reported_seeders": item.seeders})}


class Search:
    """One Find across the sites in use, each asked at the same time.

    ``fresh`` gives rows that arrived since the last call; ``finish`` waits for the rest
    and never past the deadline.
    """

    def __init__(self, text: str, entries: list[Indexer], cancelled, deadline: float, *, health: Health | None = None):
        self.health, self.deadline, self.cancelled = health or HEALTH, deadline, cancelled
        named, imdb = stremio_addons.episode(text), re.search(r"\btt\d{5,10}\b", text)
        self.report = {"enabled": 0, "asked": 0, "answered": 0, "failed": 0, "resting": 0}
        self._arrived: queue.SimpleQueue = queue.SimpleQueue()
        self._rows: dict[str, dict] = {}
        self._running: dict = {}
        runtime = task_runtime.shared()
        self._scope = runtime.scope()
        chosen = targets(entries)
        self.report["enabled"] = len(chosen)
        for one in chosen:
            wanted = torznab.queries(one.site.caps, text, named, imdb.group() if imdb else None)
            if not wanted:
                continue
            request = self.health.begin(one.id, deadline - time.monotonic())
            if request is None:
                self.report["resting"] += 1
                continue
            self.report["asked"] += 1
            future = runtime.submit("indexers", self._scope,
                                    functools.partial(self._ask, one, wanted, request))
            if future is None:
                self.health.finish(request, Fault("cancelled"))
                self.report["failed"] += 1
            else:
                self._running[future] = request

    def _stopped(self) -> bool:
        return self._scope.revoked or self.cancelled()

    def _ask(self, one: Target, wanted: list[dict], request: _Request, _scope) -> bool:
        """Ask one site; True when it answered everything it was asked."""
        fault: Fault | None = None
        try:
            categories, address = one.categories, one.address
            for params in wanted:
                full = {**params, "limit": str(one.site.caps["limit"]),
                        **({"cat": ",".join(map(str, categories))} if categories else {})}
                root = torznab.ask(address, one.entry.key, full, torznab.MAX_FEED_BYTES, self._stopped, self.deadline,
                                   header=one.entry.kind == "prowlarr")
                items = torznab.parse_items(root, address.origin)
                if not self._stopped():
                    self._arrived.put([_row(one.entry.id, item) for item in items])
        except Fault as found:
            fault = found
        except Exception:  # noqa: BLE001 - one indexer's odd answer never fails the search, and is not logged
            fault = Fault("format")
        self.health.finish(request, fault)
        return fault is None

    def fresh(self) -> list[dict]:
        found: list[dict] = []
        while True:
            try:
                batch = self._arrived.get_nowait()
            except queue.Empty:
                return found
            for row in batch:
                if row["id"] not in self._rows:
                    self._rows[row["id"]] = row
                    found.append(row.copy())

    def finish(self, on_rows=None) -> IndexerRows:
        try:
            while self._running and not self.cancelled():
                left = self.deadline - time.monotonic()
                if left <= -0.5:   # each request stops itself at the deadline; this one cannot
                    break
                wait(self._running, timeout=min(0.05 if on_rows else 0.25, left + 0.5))
                self._settle()
                if on_rows is not None and (rows := self.fresh()):
                    on_rows(rows)
            self._settle()
            stopped = self.cancelled()
            for request in self._running.values():
                if not stopped:
                    self.health.expire(request)
                self.report["failed"] += 1
            self._running = {}
        finally:
            self._scope.cancel()
        rows = self.fresh()
        if on_rows is not None and rows:
            on_rows(rows)
        found = IndexerRows(sorted(self._rows.values(), key=lambda row: -row.get("reported_seeders", 0)))
        found.report, found.coverage = dict(self.report), self._coverage(bool(found))
        found.complete = not self.report["failed"] and not self.report["resting"]
        return found

    def _settle(self) -> None:
        for future in [one for one in self._running if one.done()]:
            request = self._running.pop(future)
            self.health.finish(request, Fault("cancelled"))   # only counts for one that never got to run
            self.report["answered" if not future.cancelled() and future.result() else "failed"] += 1

    def cancel(self) -> None:
        self._scope.cancel()

    def _coverage(self, rows: bool) -> str:
        """The words Find already uses for addons, plus ``resting``: not asked because it failed just before."""
        count = self.report
        if not count["answered"]:
            return ("partial" if rows else "incomplete" if count["failed"] else "resting" if count["resting"]
                    else "no_title_lookup")
        if count["failed"] or count["resting"]:
            return "partial"
        return "searched" if rows else "no_torrents"


def picked(ticket: str, registry: Registry | None = None) -> dict | None:
    """The listed ``title`` and ``size`` of a result that had only a .torrent link, with its
    ``digest`` once known or else ``answer``: the file's bytes, or an infohash. None when it is gone.

    The file is read from the indexer itself. ``torrent_intake.listed`` checks it.
    """
    with _tickets_lock:
        held = dict(_tickets.get(ticket) or {})
    if not held:
        return None
    link, owner = held.pop("link"), held.pop("indexer")
    if held["digest"] is None:
        try:
            entry = next((e for e in (registry or Registry()).active() if e.id == owner), None)
        except OSError:
            entry = None
        if entry is None:
            return None
        deadline = time.monotonic() + FILE_SECONDS
        held["answer"] = _bounded(lambda stopped: torznab.fetch_torrent(entry.address, link, stopped, deadline),
                                  FILE_SECONDS)
    return held


def remember_pick(ticket: str, digest: str) -> None:
    """A repeated pick is the same torrent, without asking the indexer again."""
    with _tickets_lock:
        if ticket in _tickets:
            _tickets[ticket]["digest"] = digest


# ---------------------------------------------------------------- settings, host only

def _find(entries: list[Indexer], ident: object) -> Indexer:
    entry = next((one for one in entries if one.id == ident), None)
    if entry is None:
        raise ValueError("That connection is no longer in the list. Reload the page.")
    return entry


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def _check(kind: str, address: torznab.Address, key: str) -> dict:
    """What is there, as ``prowlarr.find_sites`` gives it, or ``Fault``. Used by "Test and save" and "Test"."""
    deadline = time.monotonic() + CHECK_SECONDS
    if kind == "prowlarr":
        return _bounded(lambda stopped: prowlarr.find_sites(address, key, stopped, deadline), CHECK_SECONDS)
    caps = _bounded(lambda stopped: torznab.parse_caps(torznab.ask(
        address, key, {"t": "caps"}, torznab.MAX_CAPS_BYTES, stopped, deadline)), CHECK_SECONDS)
    if not caps["modes"]:
        raise Fault("refused")
    return {"sites": [(0, caps["app"], caps)], "usenet": 0}


def _merge(found: dict, old: Indexer | None, only: int | None, room: int) -> tuple[Site, ...]:
    """The sites to keep: a choice already made stands, and a new site is ticked while there is room."""
    before = {site.id: site.on for site in old.sites} if old else {}
    listed = found["sites"]
    if len(listed) > prowlarr.MAX_LISTED:   # keep the ticked ones and the one asked for
        listed = sorted(listed, key=lambda one: not (before.get(one[0]) or one[0] == only))[:prowlarr.MAX_LISTED]
    room -= sum(before.get(ident, False) for ident, _, _ in listed)
    sites = []
    for ident, name, caps in listed:
        on = before.get(ident)
        if on is None:
            on = room > 0 and only in (None, ident)
            room -= on
        sites.append(Site(ident, name, on, caps))
    return tuple(sites)


def _found_words(found: dict, sites: tuple[Site, ...], only: int | None = None) -> str:
    """How many sites were found and ticked, and why any were not."""
    total, ticked = len(found["sites"]), sum(site.on for site in sites)
    text = _count(total, "torrent site", "torrent sites") + " found, "
    if only is not None and ticked:
        text += "and the one in the address you pasted is ticked. Tick any others you want."
    elif ticked == total:
        text += "and it is ticked." if total == 1 else "and all of them are ticked."
    else:
        text += (f"and {ticked} of them are ticked. " if ticked else "but none is ticked. ") + (
            f"SmoothCast asks at most {MAX_SITES} sites in one search, so choose the ones you want.")
    if total > len(sites):
        text += f" Only {len(sites)} can be listed here."
    if found["usenet"]:
        text += " " + _count(found["usenet"], "Usenet site was", "Usenet sites were") + " left out."
    return text


def _free_name(entries: list[Indexer]) -> str:
    taken = {one.name for one in entries}
    return next(name for n in range(1, MAX_INDEXERS + 2) if (name := "Prowlarr" if n == 1 else f"Prowlarr {n}") not in taken)


def _saved(body: dict, registry: Registry, commit=None) -> dict:
    """"Test and save": nothing is kept unless it answered and has something to search.

    ``commit`` sees the entry in the same step that saves it, and may refuse with ``ValueError`` (#10779).
    """
    kind, only = body.get("kind"), None
    if kind not in ("prowlarr", "other"):
        raise ValueError("Choose Prowlarr or another app.")
    pasted = body.get("key", "")
    if kind == "prowlarr":
        address, only = prowlarr.parse_link(body.get("address"))
        if isinstance(pasted, str) and "://" in pasted:
            raise ValueError("That looks like an address, not the API key. In Prowlarr, open Settings, then General, "
                             "and copy the API Key.")
    else:
        address = torznab.parse_address(body.get("address"))
    typed, ident, entries = torznab.valid_key(pasted), body.get("id"), registry.read()
    old = _find(entries, ident) if ident is not None else None
    if old is not None and old.kind != kind:
        raise ValueError("That connection is no longer in the list. Reload the page.")
    name = body.get("name")
    name = _free_name([one for one in entries if one is not old]) if kind == "prowlarr" and (
        not isinstance(name, str) or not name.strip()) else _name(name)
    if old is None and len(entries) >= MAX_INDEXERS:
        raise ValueError(f"Remove a connection first: {MAX_INDEXERS} is the most you can have.")
    if any(e.address == address and e is not old for e in entries):
        raise ValueError("That address is already connected. Its sites are in the list above.")
    if old is not None and not typed and old.key:
        # A saved key only ever goes to the place it was entered for.
        if old.address.origin != address.origin:
            raise ValueError("The address changed, so enter the API key again. A saved key is never sent somewhere new.")
        typed = old.key
    if kind == "prowlarr" and not typed:
        raise ValueError("Paste the API key too. In Prowlarr, open Settings, then General, and copy the API Key.")
    try:
        found = _check(kind, address, typed)
        if only is not None and only not in {ident for ident, _, _ in found["sites"]}:
            raise Fault("no_site")
    except Fault as fault:
        return {"ok": False, "saved": False, "fault": fault.kind, "message": words(fault.kind, kind, address) + " Nothing was saved."}
    new = old.id if old else secrets.token_hex(8)
    kept: list[Indexer] = []

    def change(current):
        before = _find(current, old.id) if old is not None else None
        if before is None and len(current) >= MAX_INDEXERS:
            raise ValueError(f"Remove a connection first: {MAX_INDEXERS} is the most you can have.")
        entry = Indexer(new, kind, name, address, typed, before.on if before else True,
                        _merge(found, before, only, MAX_SITES - _in_use(current, new)), before.categories if before else ())
        if commit is not None:
            commit(entry)
        kept.append(entry)
        return [entry if one.id == new else one for one in current] if before else [*current, entry]

    registry.edit(change)
    HEALTH.forget(new)
    HEALTH.finish(HEALTH.begin(new, CHECK_SECONDS, anyway=True))
    [entry] = kept
    if kind == "prowlarr":
        said = f"{name} is connected. " + _found_words(found, entry.sites, only)
    else:
        said = f"{found['sites'][0][1] or 'The app'} answered, so it is saved."
        if not entry.sites[0].on:
            said += f" It is not searched yet: SmoothCast asks at most {MAX_SITES} sites in one search. Untick another first."
    return {"ok": True, "saved": True, "id": new, "message": said}


def _too_many(number: int) -> ValueError:
    return ValueError(f"That would be {number} sites. SmoothCast asks at most {MAX_SITES} in one search, "
                      "so untick another one first.")


def _set(registry: Registry, ident: str, **fields) -> None:
    """Change one entry, refusing more sites than one search may ask."""
    def change(current):
        after = [replace(e, **fields) if e.id == ident else e for e in current]
        if (number := _in_use(after)) > MAX_SITES and number > _in_use(current):
            raise _too_many(number)
        return after
    registry.edit(change)


def _tested(entry: Indexer, registry: Registry) -> dict:
    request = HEALTH.begin(entry.id, CHECK_SECONDS, anyway=True)
    try:
        found = _check(entry.kind, entry.address, entry.key)
    except Fault as fault:
        if fault.kind == "slow":
            HEALTH.expire(request)
        HEALTH.finish(request, fault)
        return {"ok": False, "id": entry.id, "message": words(fault.kind, entry.kind, entry.address)}
    HEALTH.forget(entry.id)   # it works again, so its sites are not left resting
    HEALTH.finish(HEALTH.begin(entry.id, CHECK_SECONDS, anyway=True))
    kept: list[Site] = []

    def change(current):
        after = []
        for one in current:
            if one.id == entry.id and one.address == entry.address:
                one = replace(one, sites=_merge(found, one, None, MAX_SITES - _in_use(current, one.id)))
                kept.extend(one.sites)
            after.append(one)
        return after

    registry.edit(change)
    said = f"{entry.name} answered."
    if entry.kind == "prowlarr":
        ticked = sum(site.on for site in kept)
        said += f" {_count(len(found['sites']), 'torrent site', 'torrent sites')} found, {ticked} ticked."
    return {"ok": True, "id": entry.id, "message": said}


def change(body: object, registry: Registry | None = None, commit=None) -> dict | None:
    """Apply one host action. Returns a test result for ``save`` and ``test``. The page's own door is ``prowlarr_local.change``."""
    registry = registry or Registry()
    body = body if isinstance(body, dict) else {}
    action = body.get("action")
    if not isinstance(action, str) or action not in _ACTIONS or not set(body) <= _ACTIONS[action] | {"action"}:
        raise ValueError("Choose to save, test, switch or remove a connection.")
    if action == "save":
        return _saved(body, registry, commit)
    entry = _find(registry.read(), body.get("id"))
    if action == "test":
        return _tested(entry, registry)
    if action == "remove":
        registry.edit(lambda now: [e for e in now if e.id != entry.id])
        HEALTH.forget(entry.id)
    elif action == "switch":
        if type(body.get("on")) is not bool:
            raise ValueError("A connection is either on or off.")
        _set(registry, entry.id, on=body["on"])
    elif action == "sites":
        chosen = body.get("sites")
        if not isinstance(chosen, list) or any(type(n) is not int for n in chosen) or not set(chosen) <= {
                site.id for site in entry.sites}:
            raise ValueError("Choose from the sites in the list.")
        _set(registry, entry.id, sites=tuple(replace(site, on=site.id in chosen) for site in entry.sites))
    else:
        chosen = body.get("categories")
        if (not isinstance(chosen, list) or any(type(n) is not int for n in chosen)
                or not set(chosen) <= set(entry.offered)):
            raise ValueError("Choose from the categories in the list.")
        # Everything ticked and nothing ticked both mean "no choice made".
        wanted = tuple(n for n in entry.offered if n in chosen)
        _set(registry, entry.id, categories=() if len(wanted) == len(entry.offered) else wanted)
    return None


def _rest_words(seconds: int) -> str:
    return f"asked again in about {_count(-(-seconds // 60), 'minute', 'minutes')}"


def _site_note(target: Target) -> str:
    """Why a site that is searched did not answer; empty when there is nothing to say."""
    last, rest = HEALTH.view(target.id)
    if rest:
        return "Resting after a fault; " + _rest_words(rest) + "."
    return "" if last in ("", "ok") else "It did not answer last time."


def _state_words(entry: Indexer, notes: list[str], asked: int) -> tuple[str, str]:
    """``(tone, sentence)`` for the current state."""
    if not entry.on:
        return "off", "Off. Kept, but not searched."
    last, rest = HEALTH.view(entry.id)
    fault = words(last, entry.kind, entry.address) if last and last != "ok" else ""
    ticked = sum(site.on for site in entry.sites)
    if not ticked:
        return "bad", "No site is ticked, so nothing is searched here."
    if entry.kind == "prowlarr":
        if fault:
            return "bad", "The last test failed. " + fault
        said = f"Connected. {asked} of {_count(len(entry.sites), 'site is', 'sites are')} searched."
        quiet = sum(map(bool, notes)) - (ticked - asked)   # a site left out by kind did not fail
        return ("bad", said + f" {_count(quiet, 'site', 'sites')} did not answer last time.") if quiet else ("good", said)
    if not asked and entry.asked_categories:
        return "idle", "On. Prowlarr already searches this site, so it is not asked twice."
    if rest:
        return "bad", f"Resting after a fault; {_rest_words(rest)}. {fault}"
    if fault:
        return "bad", "The last request failed. " + fault
    return ("good", "On. It answered last time.") if last else ("idle", "On. Not asked since SmoothCast started.")


def snapshot(registry: Registry | None = None) -> dict:
    """The host's view: addresses, never a key. No part of it goes to a guest."""
    view = {"limit": MAX_INDEXERS, "max_sites": MAX_SITES,
            "category_names": {str(n): name for n, name in torznab.CATEGORIES.items()}}
    try:
        entries = (registry or Registry()).read()
    except OSError:
        return {**view, "indexers": [], "in_use": 0, "problem":
                "The private list of torrent sites on this computer could not be read safely, so none is used. "
                "Check that only your account can open it."}
    rows, asked = [], {one.id for one in targets(entries)}
    for e in entries:
        sites = [Target(e, site) for site in e.sites]
        notes = ["" if not e.on or not one.site.on else _site_note(one) if one.id in asked
                 else "Not searched: it has none of the kinds you ticked." for one in sites]
        tone, text = _state_words(e, notes, sum(one.id in asked for one in sites))
        rows.append({"id": e.id, "kind": e.kind, "name": e.name, "address": e.address.text, "on": e.on,
                     "has_key": bool(e.key),
                     "offered": e.offered, "categories": e.asked_categories, "tone": tone, "state": text,
                     "sites": [{"id": site.id, "name": site.name, "on": site.on, "note": note}
                               for site, note in zip(e.sites, notes, strict=True)] if e.kind == "prowlarr" else []})
    return {**view, "indexers": rows, "in_use": len(asked)}
