"""The host's own indexers: a private list, a search across them, and how each is doing (#10479).

An indexer is a Torznab address the host typed, usually Prowlarr or Jackett on this
computer or the home network. SmoothCast ships knowing none. Everyone who may search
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
import stremio_addons
import task_runtime
import torznab
from cache_privacy import write_private_json_atomic
from torznab import Fault

MAX_INDEXERS = 8
MAX_NAME = 40
MAX_FILE = 64 * 1024
CHECK_SECONDS = 10.0
FILE_SECONDS = 8.0            # the page gives a download request ten
MAX_TICKETS = 1024        # more than one search can name
TICKET = re.compile(r"file-[0-9a-f]{40}\Z")
BACKOFF, MAX_BACKOFF = 30, 900
# Outrunning our own time share once may be a slow query. Twice in a row is a
# failure, if each share was long enough to judge the indexer by.
OVERRUN_LIMIT, MIN_OVERRUN_SECONDS = 2, 1.5
_ACTIONS = {"save": {"id", "name", "address", "key"}, "test": {"id"}, "remove": {"id"},
            "switch": {"id", "on"}, "categories": {"id", "categories"}}
_WORDS = {
    "name": "No computer was found by that name. Check the spelling, or use its number, such as 192.168.1.20.",
    "address": "That name does not lead where it should: an internet name must not lead into a home network, "
               "or a home name out of it. For an indexer at home, use its number, such as 192.168.1.20.",
    "connect": "Nothing answered at that address. Check that the app is running and that the address and port are right.",
    "certificate": "The secure connection could not be trusted, so the key was not sent. On your home network "
                   "you can use http:// instead.",
    "slow": "The app did not answer in time. Try again; if it repeats, open the app and see whether it is busy.",
    "busy": "The app asked for a pause before the next request. Try again later.",
    "key": "The app refused the API key. Copy it again from the app.",
    "missing": "The app answered, but it has no indexer at that address. Copy the indexer's own Torznab address.",
    "setup": "The app knows this indexer, but it is not set up there yet. Finish it in the app, then test again.",
    "moved": "The app pointed to a different address, which SmoothCast never follows. Enter that address instead.",
    "format": "Something answered, but not a torrent indexer. Copy the indexer's own Torznab address from the app.",
    "refused": "The app could not do what was asked. Open the app and check this indexer there.",
}
_OTHER = "The app answered with a fault of its own. Open the app and check this indexer there."


def words(kind: str) -> str:
    """Our own sentence for a failure; an indexer's text is never repeated."""
    return _WORDS.get(kind, _OTHER)


# ---------------------------------------------------------------- the private list

@dataclass(frozen=True)
class Indexer:
    id: str
    name: str
    address: torznab.Address
    key: str = field(repr=False)
    on: bool
    caps: dict
    categories: tuple[int, ...] = ()   # the host's choice; empty means everything offered

    @property
    def asked_categories(self) -> list[int]:
        return [n for n in self.caps["categories"] if not self.categories or n in self.categories]


def _caps(value: dict) -> dict:
    modes, limit = value["modes"], value["limit"]
    if (not isinstance(modes, dict) or type(limit) is not int or not 1 <= limit <= torznab.MAX_ROWS
            or any(t not in torznab.MODES.values() or not isinstance(p, list) or not set(p) <= set(torznab.PARAMETERS)
                   for t, p in modes.items())
            or not isinstance(value["categories"], list) or not set(value["categories"]) <= set(torznab.CATEGORIES)):
        raise ValueError
    return {"app": torznab.label(value["app"], 40), "modes": modes, "categories": value["categories"], "limit": limit}


def _entry(row: dict) -> Indexer:
    if (set(row) != {"id", "name", "address", "key", "on", "caps", "categories"} or type(row["on"]) is not bool
            or not isinstance(row["id"], str) or not re.fullmatch(r"[0-9a-f]{16}", row["id"])):
        raise ValueError
    caps, chosen = _caps(row["caps"]), tuple(row["categories"])
    if not set(chosen) <= set(caps["categories"]):
        raise ValueError
    return Indexer(row["id"], _name(row["name"]), torznab.parse_address(row["address"]),
                   torznab.valid_key(row["key"]), row["on"], caps, chosen)


def _name(value: object) -> str:
    name = torznab.label(value, MAX_NAME + 1) if isinstance(value, str) else ""
    if not name or len(name) > MAX_NAME:
        raise ValueError(f"Give the indexer a name of up to {MAX_NAME} characters.")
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
            raise OSError("The private indexer list on this computer could not be read.") from None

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
                    {"id": e.id, "name": e.name, "address": e.address.text, "key": e.key, "on": e.on,
                     "caps": e.caps, "categories": list(e.categories)} for e in entries]})
            except OSError:
                raise OSError("The private indexer list on this computer could not be saved.") from None
            return entries

    def active(self) -> list[Indexer]:
        return [one for one in self.read() if one.on]


def signature(entries: list[Indexer]) -> str:
    """Cache identity of the indexers in use. The key is not part of it."""
    return hashlib.sha256(json.dumps([[e.id, e.address.text, e.asked_categories, e.caps] for e in entries],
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
            self._states.pop(indexer, None)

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
    """One Find across the indexers in use, each asked at the same time.

    ``fresh`` gives rows that arrived since the last call; ``finish`` waits for the rest
    and never past the deadline.
    """

    def __init__(self, text: str, entries: list[Indexer], cancelled, deadline: float, *, health: Health | None = None):
        self.health, self.deadline, self.cancelled = health or HEALTH, deadline, cancelled
        named, imdb = stremio_addons.episode(text), re.search(r"\btt\d{5,10}\b", text)
        self.report = {"enabled": len(entries), "asked": 0, "answered": 0, "failed": 0, "resting": 0}
        self._arrived: queue.SimpleQueue = queue.SimpleQueue()
        self._rows: dict[str, dict] = {}
        self._running: dict = {}
        runtime = task_runtime.shared()
        self._scope = runtime.scope()
        for entry in entries:
            wanted = torznab.queries(entry.caps, text, named, imdb.group() if imdb else None)
            if not wanted:
                continue
            request = self.health.begin(entry.id, deadline - time.monotonic())
            if request is None:
                self.report["resting"] += 1
                continue
            self.report["asked"] += 1
            future = runtime.submit("indexers", self._scope,
                                    functools.partial(self._ask, entry, wanted, request))
            if future is None:
                self.health.finish(request, Fault("cancelled"))
                self.report["failed"] += 1
            else:
                self._running[future] = request

    def _stopped(self) -> bool:
        return self._scope.revoked or self.cancelled()

    def _ask(self, entry: Indexer, wanted: list[dict], request: _Request, _scope) -> bool:
        """Ask one indexer; True when it answered everything it was asked."""
        fault: Fault | None = None
        try:
            categories = entry.asked_categories
            for params in wanted:
                full = {**params, "limit": str(entry.caps["limit"]),
                        **({"cat": ",".join(map(str, categories))} if categories else {})}
                root = torznab.ask(entry.address, entry.key, full, torznab.MAX_FEED_BYTES, self._stopped, self.deadline)
                items = torznab.parse_items(root, entry.address.origin)
                if not self._stopped():
                    self._arrived.put([_row(entry.id, item) for item in items])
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


def resolve(ticket: str, registry: Registry | None = None) -> str:
    """The magnet link for a picked result that had only a .torrent link.

    The file is read from the indexer itself, checked exactly like one a guest uploads,
    and only its infohash is used.
    """
    from link_acquisition import _MAGNET_CACHE, LinkError, Source
    import torrent_intake

    gone = LinkError(410, "That result is no longer available. Search again.")
    with _tickets_lock:
        held = dict(_tickets.get(ticket) or {})
    if not held:
        raise gone
    if held["digest"] is None:
        try:
            entry = next((e for e in (registry or Registry()).active() if e.id == held["indexer"]), None)
        except OSError:
            entry = None
        if entry is None:
            raise gone
        try:
            deadline = time.monotonic() + FILE_SECONDS
            answer = _bounded(lambda stopped: torznab.fetch_torrent(entry.address, held["link"], stopped, deadline),
                              FILE_SECONDS)
        except Fault:
            raise LinkError(502, "The indexer did not hand over that torrent. Try again, or pick another result.") from None
        held["digest"] = answer if isinstance(answer, str) else torrent_intake.inspect_file(answer)["url"][-40:]
        with _tickets_lock:
            if ticket in _tickets:
                _tickets[ticket]["digest"] = held["digest"]
    # The download then shows the title it was listed with, as for a result found by infohash.
    _MAGNET_CACHE.put(("file", ticket), [{"id": held["digest"], "title": held["title"], "size": held["size"]}])
    return Source("magnet", held["digest"]).url


# ---------------------------------------------------------------- settings, host only

def _find(entries: list[Indexer], ident: object) -> Indexer:
    entry = next((one for one in entries if one.id == ident), None)
    if entry is None:
        raise ValueError("That indexer is no longer in the list. Reload the page.")
    return entry


def _check(address: torznab.Address, key: str) -> dict:
    """What the indexer offers, or ``Fault``. Used by "Test and save" and "Test"."""
    deadline = time.monotonic() + CHECK_SECONDS
    caps = _bounded(lambda stopped: torznab.parse_caps(torznab.ask(
        address, key, {"t": "caps"}, torznab.MAX_CAPS_BYTES, stopped, deadline)), CHECK_SECONDS)
    if not caps["modes"]:
        raise Fault("refused")
    return caps


def _able(caps: dict) -> str:
    modes = caps["modes"]
    ways = [name for name, found in (
        ("title", any("q" in params for params in modes.values())),
        ("season and episode", {"season", "ep"} <= set(modes.get("tvsearch", ()))),
        ("IMDb number", any("imdbid" in params for params in modes.values()))) if found]
    return "It can search by " + (" and ".join([", ".join(ways[:-1]), ways[-1]]) if len(ways) > 1 else ways[0]) + "." if ways else ""


def _saved(body: dict, registry: Registry) -> tuple[str, dict]:
    """"Test and save": nothing is kept unless the indexer answered."""
    name, address, typed = _name(body.get("name")), torznab.parse_address(body.get("address")), torznab.valid_key(body.get("key", ""))
    ident, entries = body.get("id"), registry.read()
    old = _find(entries, ident) if ident is not None else None
    if old is None and len(entries) >= MAX_INDEXERS:
        raise ValueError(f"Remove an indexer first: {MAX_INDEXERS} is the most you can connect.")
    if any(e.address == address and e is not old for e in entries):
        raise ValueError("That indexer is already in the list.")
    if old is not None and not typed and old.key:
        # A saved key only ever goes to the place it was entered for.
        if old.address.origin != address.origin:
            raise ValueError("The address changed, so enter the API key again. A saved key is never sent somewhere new.")
        typed = old.key
    caps = _check(address, typed)
    entry = Indexer(old.id if old else secrets.token_hex(8), name, address, typed, old.on if old else True, caps,
                    tuple(n for n in old.categories if n in caps["categories"]) if old else ())

    def change(current):
        if old is None:
            if len(current) >= MAX_INDEXERS:
                raise ValueError(f"Remove an indexer first: {MAX_INDEXERS} is the most you can connect.")
            return [*current, entry]
        _find(current, old.id)
        return [entry if one.id == old.id else one for one in current]

    registry.edit(change)
    HEALTH.forget(entry.id)
    HEALTH.finish(HEALTH.begin(entry.id, CHECK_SECONDS, anyway=True))
    return entry.id, caps


def change(body: object, registry: Registry | None = None) -> dict | None:
    """Apply one host action. Returns a test result for ``save`` and ``test``."""
    registry = registry or Registry()
    body = body if isinstance(body, dict) else {}
    action = body.get("action")
    if action not in _ACTIONS or not set(body) <= _ACTIONS[action] | {"action"}:
        raise ValueError("Choose to save, test, switch or remove an indexer.")
    if action == "save":
        try:
            ident, caps = _saved(body, registry)
        except Fault as fault:
            return {"ok": False, "saved": False, "message": words(fault.kind) + " Nothing was saved."}
        return {"ok": True, "saved": True, "id": ident,
                "message": f"{caps['app'] or 'The app'} answered, so it is saved. {_able(caps)}".strip()}
    entry = _find(registry.read(), body.get("id"))
    if action == "test":
        request = HEALTH.begin(entry.id, CHECK_SECONDS, anyway=True)
        try:
            caps = _check(entry.address, entry.key)
        except Fault as fault:
            if fault.kind == "slow":
                HEALTH.expire(request)
            HEALTH.finish(request, fault)
            return {"ok": False, "id": entry.id, "message": words(fault.kind)}
        HEALTH.finish(request)
        registry.edit(lambda now: [replace(e, caps=caps, categories=tuple(n for n in e.categories if n in caps["categories"]))
                                   if e.id == entry.id and e.address == entry.address else e for e in now])
        return {"ok": True, "id": entry.id, "message": f"{entry.name} answered. {_able(caps)}".strip()}
    if action == "remove":
        registry.edit(lambda now: [e for e in now if e.id != entry.id])
        HEALTH.forget(entry.id)
    elif action == "switch":
        if type(body.get("on")) is not bool:
            raise ValueError("An indexer is either on or off.")
        registry.edit(lambda now: [replace(e, on=body["on"]) if e.id == entry.id else e for e in now])
    else:
        chosen = body.get("categories")
        if (not isinstance(chosen, list) or any(type(n) is not int for n in chosen)
                or not set(chosen) <= set(entry.caps["categories"])):
            raise ValueError("Choose from the categories this indexer offers.")
        # Everything ticked and nothing ticked both mean "no choice made".
        kept = tuple(n for n in entry.caps["categories"] if n in chosen)
        kept = () if len(kept) == len(entry.caps["categories"]) else kept
        registry.edit(lambda now: [replace(e, categories=kept) if e.id == entry.id else e for e in now])
    return None


def _state_words(entry: Indexer) -> tuple[str, str]:
    """``(tone, sentence)`` for the current state."""
    if not entry.on:
        return "off", "Off. Kept, but not asked."
    last, rest = HEALTH.view(entry.id)
    if rest:
        minutes = -(-rest // 60)
        return "bad", f"Resting after a fault; asked again in about {minutes} minute{'' if minutes == 1 else 's'}. {words(last)}"
    if last == "ok":
        return "good", "On. It answered last time."
    if last:
        return "bad", "On, but the last request failed. " + words(last)
    return "idle", "On. Not asked since SmoothCast started."


def snapshot(registry: Registry | None = None) -> dict:
    """The host's view: addresses, never a key. No part of it goes to a guest."""
    view = {"limit": MAX_INDEXERS, "category_names": {str(n): name for n, name in torznab.CATEGORIES.items()}}
    try:
        entries = (registry or Registry()).read()
    except OSError:
        return {**view, "indexers": [], "problem": "The private indexer list on this computer could not be read safely, so no "
                                                   "indexer is used. Check that only your account can open it."}
    rows = []
    for e in entries:
        tone, text = _state_words(e)
        rows.append({"id": e.id, "name": e.name, "address": e.address.text, "app": e.caps["app"], "on": e.on,
                     "has_key": bool(e.key), "unencrypted": e.address.unencrypted and bool(e.key),
                     "offered": e.caps["categories"], "categories": e.asked_categories, "tone": tone, "state": text})
    return {**view, "indexers": rows}
