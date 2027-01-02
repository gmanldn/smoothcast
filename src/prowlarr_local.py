"""The Prowlarr on the SmoothCast computer: found, connected and followed without typing (#10779).

Owner request, 1 January 2027: setting up one's own Prowlarr on one's own computer is
automatic. Nothing wider is: no network scan, no download, no choice of torrent sites.

What is read is Prowlarr's own ``config.xml``, in the folders its wiki documents
(wiki.servarr.com/prowlarr/appdata-directory and its Linux installation page; checked against
``AppFolderInfo.cs`` and ``ConfigFileProvider.cs``, 1 January 2027). It is read as the user
SmoothCast runs as, never with more rights, and its text is not trusted: any user of a Windows
computer may edit it. It only ever gives a port, a path and a key for *this* computer, through
the same checks as a typed address. It is acted on without a press only when the file and its
folder belong to who they should (``file_owner``).

Turning it off, removing it or changing it by hand is the host's decision and is kept: only a
press connects again. A look that is under way never undoes a decision made meanwhile.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import stat
import sys
import threading
import time
from typing import NamedTuple

import file_owner
import indexers
import prowlarr
import torznab
from cache_privacy import write_private_json_atomic

PORT = 9696                # DEFAULT_PORT in ConfigFileProvider.cs
MAX_CONFIG = 64 * 1024
LOOK_SECONDS = 4.0
WAIT_SECONDS = 30.0        # a second look waits for the first, so two never connect the same one twice
_SITE = "https://prowlarr.com/"
_SYSTEMS = {"win32": ("Windows", "windows"), "darwin": ("macOS", "macos")}
_NO_SITES = {"no_sites": "no torrent sites yet", "usenet_only": "only Usenet sites, which SmoothCast cannot use",
             "no_use": "no site for films, TV, audio or books"}
_ADD = "In Prowlarr, open Indexers, press Add Indexer and add a torrent site. Then press Check again."
_KEY = ("In Prowlarr, open Settings, then General, and copy the API Key. Paste it here and press Connect.")
_AGAIN = "Then press Check again."
_REFUSED = "Prowlarr did not accept that key. " + _KEY


class Unreadable(Exception):
    """Prowlarr's file is there, but this account may not read it, or it is not what it should be."""


@dataclass(frozen=True)
class Config:
    address: torznab.Address
    key: str = field(repr=False)
    trusted: bool = False      # the file belongs to who it should, so no press is needed
    bound: bool = False        # Prowlarr was told to answer at one network address only, so not here


@dataclass(frozen=True)
class State:
    """What the last look found: a word, the page's sentence and next step, and where it is."""
    # "", connected, off, removed, found, moved, key, sites, address, trouble, stopped or missing
    word: str = ""
    text: str = ""
    step: str = ""
    address: torznab.Address | None = None


_lock = threading.Lock()
_last = State()


# ---------------------------------------------------------------- what is on this computer

def _folders(platform: str, environ, home: Path) -> list[Path]:
    """Prowlarr's documented data folders, most likely first."""
    if platform == "win32":
        return [Path(environ.get("ProgramData") or r"C:\ProgramData") / "Prowlarr"]
    user = home / ".config" / "Prowlarr"
    if platform == "darwin":
        return [home / "Library" / "Application Support" / "Prowlarr", user]
    given = environ.get("XDG_CONFIG_HOME") or ""   # .NET uses it only when it is a whole path
    found = [Path(given) / "Prowlarr"] if given.startswith("/") else []
    return list(dict.fromkeys([*found, user, Path("/var/lib/prowlarr")]))


def _under_test() -> bool:
    return os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1"


def places() -> list[Path]:
    """The folders to look in. None under test, so a test never reads the real ones."""
    if _under_test():
        return []
    try:
        return _folders(sys.platform, os.environ, Path.home())
    except RuntimeError:   # an account with no home folder
        return []


def usual() -> torznab.Address | None:
    """Where Prowlarr answers unless it was told otherwise. None under test."""
    return None if _under_test() else _here(PORT)


def _here(port: int, path: str = "") -> torznab.Address:
    return torznab.parse_address(f"http://localhost:{port}{path}")


def read_config(folder: Path) -> Config | None:
    """Port, path and key from ``config.xml``; None when there is no such file, else ``Unreadable``."""
    path = folder / "config.xml"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    # Windows has no O_NOFOLLOW: there a link is looked for first, and the opened file must be the same one.
    if file_owner.is_link(path) or sys.platform == "win32" and file_owner.is_link(folder):
        raise Unreadable
    try:
        seen = os.lstat(path)
        fd = os.open(path, flags)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        raise Unreadable from None
    try:
        with os.fdopen(fd, "rb") as handle:
            opened = os.fstat(handle.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(seen, opened):
                raise Unreadable
            trusted = file_owner.expected(handle.fileno(), folder, "prowlarr")
            raw = handle.read(MAX_CONFIG + 1)
        if len(raw) > MAX_CONFIG:
            raise Unreadable
        root = torznab.parse_xml(raw)
        if root.tag != "Config":
            raise Unreadable
        port = (root.findtext("Port") or str(PORT)).strip()
        base = (root.findtext("UrlBase") or "").strip().strip("/")
        if not (port.isascii() and port.isdigit() and 1 <= int(port[:6]) <= 65535):
            raise Unreadable
        # Plain http on this computer works beside https, unless Prowlarr is bound to another address.
        return Config(_here(int(port), f"/{base}" if base else ""), torznab.valid_key(root.findtext("ApiKey") or ""),
                      trusted, _elsewhere(root.findtext("BindAddress") or ""))
    except (OSError, ValueError):   # Fault is an OSError; neither is passed on, as both can quote the file
        raise Unreadable from None


def _elsewhere(bind: str) -> bool:
    """A bind address that leaves ``localhost`` unanswered. The address itself is never used."""
    bind = bind.strip().strip("[]").casefold()
    return bind not in ("", "*", "+", "0.0.0.0", "::", "::1", "localhost") and not bind.startswith("127.")


def _configs() -> tuple[list[Config], bool]:
    """Every readable one, and whether there is one this account cannot read."""
    found, hidden = [], False
    for folder in places():
        try:
            one = read_config(folder)
        except Unreadable:
            hidden = True
            continue
        if one is not None:
            found.append(one)
    return found, hidden


def _answering(configs: list[Config]) -> torznab.Address | None:
    """A Prowlarr that answers where a file says or at the usual address, known by its sign-in page. Sends no key."""
    where = dict.fromkeys([*(one.address for one in configs), *filter(None, [usual()])])
    return next(filter(None, map(_recognised, where)), None)


def _recognised(at: torznab.Address) -> torznab.Address | None:
    deadline = time.monotonic() + LOOK_SECONDS
    try:
        return indexers._bounded(lambda stopped: prowlarr.recognise(at, stopped, deadline), LOOK_SECONDS)
    except torznab.Fault:
        return None


# ---------------------------------------------------------------- the host's decision

class Decision(NamedTuple):
    """What is remembered about the Prowlarr here. Holds no key or address."""
    ident: str = ""            # the connection that stands for it
    automatic: bool = False    # we connected it, so we may follow it to a new address
    removed: bool = False      # the host does not want it


class Choice:
    """The decision on disk."""

    def __init__(self, path: Path | None = None):
        self.path = path or indexers.Registry().path.with_name("automatic.json")

    def read(self) -> Decision:
        """Anything unreadable counts as removed: never connect on a guess."""
        try:
            with open(self.path, "rb") as handle:
                data = json.loads(handle.read(4096))
            if set(data) != {"schema", "id", "automatic", "removed"} or data["schema"] != 1 \
                    or not isinstance(data["id"], str) or {type(data["automatic"]), type(data["removed"])} != {bool}:
                raise ValueError
            return Decision(data["id"], data["automatic"], data["removed"])
        except FileNotFoundError:
            return Decision()
        except (OSError, ValueError, TypeError, RecursionError):
            return Decision(removed=True)

    def save(self, now: Decision) -> None:
        if self.read() == now and self.path.exists():
            return
        try:
            write_private_json_atomic(self.path, {"schema": 1, "id": now.ident, "automatic": now.automatic, "removed": now.removed})
        except OSError:
            raise OSError("Your choice about Prowlarr could not be saved on this computer, so nothing was changed.") from None


class Overtaken(ValueError):
    """The host decided something while a look was under way, so the look keeps its hands off."""


_together = indexers._registry_lock   # the list and the decision change as one step; never held over a request
_decided = 0                          # counts the host's decisions


def _decide(now: Decision) -> None:
    """The host's own decision. A look that began before it can no longer save anything."""
    global _decided
    with _together:
        _decided += 1
        Choice().save(now)


def _note(now: Decision, since: int) -> None:
    """A look's note, kept only if the host has decided nothing since it began."""
    with _together:
        if since != _decided:
            raise Overtaken
        Choice().save(now)


def is_here(entry: indexers.Indexer) -> bool:
    """A Prowlarr at an address that can only be this computer."""
    return entry.kind == "prowlarr" and (entry.address.host in ("localhost", "::1") or entry.address.host.startswith("127."))


def _same(one: torznab.Address, two: torznab.Address) -> bool:
    return (one.port, one.path) == (two.port, two.path)   # both are on this computer, by whichever name


def _stands(entry: indexers.Indexer, ident: str, configs: list[Config]) -> bool:
    """Whether this connection is the Prowlarr here, under whatever name it was typed.

    Its key tells: a key equal to the one in the file is the same Prowlarr. Nothing is sent to find out.
    """
    return entry.kind == "prowlarr" and (entry.id == ident or is_here(entry) or any(entry.key == one.key != "" for one in configs))


def _ours(entries, ident: str, configs: list[Config]):
    """The connection that stands for the Prowlarr here: the remembered one, one with its key or address, or the first."""
    mine = [one for one in entries if _stands(one, ident, configs)]
    for test in (lambda one: one.id == ident, lambda one: any(one.key == at.key for at in configs),
                 lambda one: any(_same(one.address, at.address) for at in configs)):
        if found := next(filter(test, mine), None):
            return found
    return next(iter(mine), None)


# ---------------------------------------------------------------- looking

def look(registry: indexers.Registry | None = None, *, fresh: bool = True, pressed: bool = False) -> State:
    """Find it, connect it, or follow a changed key or port. ``fresh`` also reads its sites again.

    ``pressed`` is the host's Connect: it also allows what is not done without one.
    """
    global _last
    if not _lock.acquire(timeout=WAIT_SECONDS if fresh else 0):
        return _last
    try:
        _last = _look(registry or indexers.Registry(), fresh, pressed)
    except Overtaken:   # ``view`` tells the host's decision from the list
        _last = State()
    except OSError:   # the private list cannot be read or saved
        _last = State("trouble", "Prowlarr could not be connected, because this computer could not save it.",
                      "Check that the disk is not full, then press Check again.")
    finally:
        _lock.release()
    return _last


def tick(due: bool = True) -> None:
    """The slow check. Costs one small file read while connected, and nothing at all once removed.

    Not ``due`` is the quicker beat in between, used only while Prowlarr is not running.
    """
    stopped = _last.word == "stopped"
    if (due or stopped) and not Choice().read().removed:
        look(fresh=stopped)


def _look(registry: indexers.Registry, fresh: bool, pressed: bool) -> State:
    since = _decided   # before anything is read, so no decision can slip in between
    known, (configs, hidden) = Choice().read(), _configs()
    entry = _ours(registry.read(), known.ident, configs)
    if entry is not None:
        automatic = known.automatic and entry.id == known.ident
        if entry.id == known.ident or any(entry.key == one.key or _same(entry.address, one.address) for one in configs):
            _note(Decision(entry.id, automatic), since)
        if not entry.on:   # switched off means left alone
            return State("off", address=entry.address)
        return _follow(entry, automatic, configs, registry, fresh, pressed, since)
    if known.removed:
        return State("removed") if configs or hidden or _answering(configs) else _missing()
    return _first(configs, hidden, registry, pressed, since)


def _first(configs: list[Config], hidden: bool, registry, pressed: bool, since: int) -> State:
    """Nothing stands for it yet: connect it, or say what is missing."""
    found: list[State] = []
    for one in configs:   # an old folder can be left behind, so the next is tried too
        if one.bound:     # it is not the one at localhost, so its key is not sent there
            found.append(_by_address())
        elif one.key and (one.trusted or pressed) and not (found and found[-1].word == "connected"):
            found.append(_connect(one, registry, since))
    best = min(found, key=lambda one: ("connected", "sites", "trouble", "key", "address", "stopped").index(one.word), default=None)
    if best is not None and best.word not in ("address", "stopped"):
        return best
    waiting = [one for one in configs if one.key and not (one.trusted or one.bound or pressed)]
    if at := _answering(configs):
        if any(_same(one.address, at) for one in waiting):
            return State("found", "Prowlarr found on this computer.", "Press Connect to use it.", at)
        return _needs_key(at)
    return best or (_stopped() if hidden or configs else _missing())


def _follow(entry, automatic: bool, configs: list[Config], registry, fresh: bool, pressed: bool, since: int) -> State:
    """Use a changed key or port. The saved one stays until the new one has answered.

    An address is only followed for a connection we made, or on a press, and only when the old one no longer works.
    """
    here, barred, fault = is_here(entry), False, _tested(entry, registry) if pressed else ""
    if not any(entry.key == one.key and (not here or _same(entry.address, one.address)) for one in configs):
        for one in sorted(configs, key=lambda one: not _same(entry.address, one.address)):
            same = here and _same(entry.address, one.address)
            if not one.key or one.bound:
                continue
            if not same and not fault:
                fault = _tested(entry, registry)
                if not fault:
                    break
            if not pressed and not (one.trusted and (automatic or same)):
                # The saved key at a silent address: it has only moved if it answers at the other one.
                barred = barred or entry.key != one.key or fault != "connect" or _recognised(one.address) is not None
                continue
            at = entry.address if same else one.address
            if _save(at, one.key, registry, _commit(since, automatic), entry)["ok"]:
                return State("connected", address=at)
    if fresh and not fault:
        fault = _tested(entry, registry)
    fault = fault or _fault(entry)
    if fault and barred:
        return State("moved", "Prowlarr on this computer has a new address or key.", "Press Connect to use it.", entry.address)
    if fault == "connect" and here and any(one.bound for one in configs):
        return _by_address()
    return _faulty(fault, entry.address, saved=True) if fault else State("connected", address=entry.address)


def _fault(entry) -> str:
    last = indexers.HEALTH.view(entry.id)[0]
    return "" if last == "ok" else last


def _tested(entry, registry) -> str:
    """Ask it now: the fault's word, or nothing when it works."""
    indexers._tested(entry, registry)
    return _fault(entry)


def _commit(since: int, automatic: bool):
    def commit(entry):
        _note(Decision(entry.id, automatic), since)
    return commit


def _save(address: torznab.Address, key: str, registry, commit, entry=None) -> dict:
    """The page's own "Test and save". A refusal is an answer here, not an error."""
    try:
        return indexers._saved({"kind": "prowlarr", "address": address.text, "key": key,
                                **({"id": entry.id, "name": entry.name} if entry else {})}, registry, commit)
    except Overtaken:
        raise
    except ValueError as refused:   # every connection is in use, or the entry was removed meanwhile
        return {"ok": False, "fault": "", "message": str(refused)}


def _connect(one: Config, registry, since: int) -> State:
    done = _save(one.address, one.key, registry, _commit(since, True))
    if done["ok"]:
        return State("connected", address=one.address)
    if not done["fault"]:
        return State("trouble", "Prowlarr is on this computer, but could not be connected.", done["message"], one.address)
    return _faulty(done["fault"], one.address)


def _faulty(fault: str, address: torznab.Address, *, saved: bool = False) -> State:
    """Our own words for a Prowlarr on this computer. The advice for a typed address does not fit here."""
    if fault == "key":
        return State("key", "Prowlarr is on this computer, but it no longer accepts the saved key.", _KEY, address) \
            if saved else _needs_key(address)
    if fault == "all_off":
        return State("sites", "Prowlarr is on this computer, but its torrent sites are switched off there.",
                     "In Prowlarr, open Indexers and switch one on. " + _AGAIN, address)
    if fault in _NO_SITES:
        return State("sites", f"Prowlarr is on this computer, but it has {_NO_SITES[fault]}.", _ADD, address)
    if fault in ("connect", "name"):
        return _stopped()
    if fault in ("slow", "busy"):
        return State("trouble", "Prowlarr is on this computer, but it is busy.", "Wait a minute. " + _AGAIN, address)
    return State("trouble", "Prowlarr should be on this computer, but the answer was not one SmoothCast can use.",
                 "Open Prowlarr and check that it works there. " + _AGAIN, address)


def _needs_key(address: torznab.Address) -> State:
    return State("key", "Prowlarr is on this computer, but SmoothCast needs its key.", _KEY, address)


def _by_address() -> State:
    return State("address", "Prowlarr is on this computer, but it only answers at its network address.",
                 'Open "Prowlarr is on another computer" below and paste the address your browser shows for Prowlarr, and its API key.')


def _stopped() -> State:
    return State("stopped", "Prowlarr is set up on this computer, but it is not answering.", "Start Prowlarr. " + _AGAIN)


def _missing() -> State:
    return State("missing", "Prowlarr was not found on this computer.",
                 "It is a free app. Get it from prowlarr.com, install it, then press Check again. SmoothCast works without it.")


# ---------------------------------------------------------------- what the host presses

def connect(key: object, registry: indexers.Registry) -> dict | None:
    """The host's own press: it ends an earlier Remove or Turn off. ``key`` is only for a key we could not read."""
    global _last
    typed = torznab.valid_key(key if key is not None else "")
    if "://" in typed:
        raise ValueError("That looks like an address, not the API key. " + _KEY)
    with _together:
        known = Choice().read()
        entry = _ours(registry.read(), known.ident, _configs()[0])
        _decide(Decision(known.ident, known.automatic))
        if entry is not None and not entry.on:
            indexers._set(registry, entry.id, on=True)
        since = _decided   # read here, so a decision after this one is never overruled
    if not typed:
        look(registry, pressed=entry is None or _last.word == "moved")
        return None
    with _lock:
        try:
            if entry is not None:   # its saved key stopped working, and there is no file to read the new one from
                automatic = known.automatic and entry.id == known.ident
                done = _save(entry.address, typed, registry, _commit(since, automatic), entry)
                return None if done["ok"] else {"ok": False, "message": _REFUSED if done["fault"] == "key"
                                                else _faulty(done["fault"], entry.address).text if done["fault"] else done["message"]}
            at = _last.address if _last.word == "key" else None
            if at is None:
                raise ValueError("Press Check again first.")
            found = _connect(Config(at, typed), registry, since)
        except Overtaken:
            return None
        if found.word == "key":
            return {"ok": False, "message": _REFUSED}
        _last = found
    return None


def _ignore(registry: indexers.Registry) -> None:
    """"Do not use it". The page can be behind, so a connection we made meanwhile goes too; one the host typed stays."""
    with _together:
        known = Choice().read()
        _decide(Decision(removed=True))
        if known.automatic and known.ident:
            registry.edit(lambda now: [one for one in now if one.id != known.ident])
            indexers.HEALTH.forget(known.ident)


def _by_hand(entry: indexers.Indexer) -> None:
    """The host saved a connection: from now on its address is theirs, and is not followed."""
    known, configs = Choice().read(), _configs()[0]
    if _stands(entry, "", configs):
        _decide(Decision(entry.id if known.ident in ("", entry.id) else known.ident,
                         known.automatic and known.ident not in ("", entry.id)))
    elif entry.id == known.ident:   # it now leads somewhere else, so the one here is no longer wanted
        _decide(Decision(removed=True))


def change(body: object, registry: indexers.Registry | None = None) -> dict | None:
    """Every action of the Settings page on indexers; the ones about this computer are answered here."""
    registry = registry or indexers.Registry()
    given = body if isinstance(body, dict) else {}
    action = given.get("action")
    if action in ("find", "connect", "ignore") and set(given) <= ({"action", "key"} if action == "connect" else {"action"}):
        if action == "connect":
            return connect(given.get("key"), registry)
        if action == "ignore":
            _ignore(registry)
        else:
            look(registry)
        return None
    if action not in ("remove", "switch"):
        return indexers.change(body, registry, _by_hand)
    configs = _configs()[0]
    with _together:   # the decision goes first, so that a failure to remember it also keeps the entry
        known = Choice().read()
        if any(one.id == given.get("id") and _stands(one, known.ident, configs) for one in registry.read()):
            if action == "remove":
                _decide(Decision(removed=True))
            elif type(given.get("on")) is bool:
                _decide(Decision(str(given["id"]), known.automatic and known.ident == given["id"]))
        return indexers.change(body, registry)


def snapshot() -> dict:
    """The host's view of every connection, with the line about this computer. Never a key, never for a guest."""
    shown = indexers.snapshot()
    if "problem" in shown:
        return shown
    try:
        return {**shown, "local": view(indexers.Registry().read(), shown["indexers"])}
    except OSError:
        return shown


def view(entries: list[indexers.Indexer], rows: list[dict]) -> dict:
    """The host's line about the Prowlarr here. Reads two private files and asks nothing."""
    known, last = Choice().read(), _last
    entry = _ours(entries, known.ident, [])
    if entry is not None:
        row = next((one for one in rows if one["id"] == entry.id), {"tone": "idle", "state": ""})
        last = _connected(entry, row, last)
    elif known.removed and last.word != "missing":
        last = State("removed", "SmoothCast does not use the Prowlarr on this computer.", "Press Connect to use it.")
    elif last.word in ("connected", "off", "removed", "moved"):
        last = State()
    tones = {"connected": "good", "": "idle", "off": "idle", "removed": "idle", "missing": "idle", "trouble": "bad"}
    tone = row["tone"] if entry is not None and last.word == "connected" else tones.get(last.word, "todo")
    name, part = _SYSTEMS.get(sys.platform, ("Linux", "linux"))
    return {"state": last.word, "tone": tone, "text": last.text, "step": last.step,
            "id": entry.id if entry else "", "on": entry is not None and entry.on,
            "open": last.address.text if last.address and last.word in ("sites", "key") else "",
            "get": f"{_SITE}#downloads-v3-{part}" if last.word == "missing" else "", "system": name}


def _connected(entry: indexers.Indexer, row: dict, last: State) -> State:
    if not entry.on:
        return State("off", "Prowlarr on this computer is turned off here.", "Press Turn on to search with it again.")
    if fault := _fault(entry):
        return last if last.word in ("moved", "address") else _faulty(fault, entry.address, saved=True)
    if row["tone"] != "good":
        return State("connected", row["state"], "", entry.address)
    total, ticked = len(entry.sites), sum(site.on for site in entry.sites)
    sites = indexers._count(total, "torrent site", "torrent sites")
    return State("connected", f"Prowlarr found on this computer and connected. {sites}" + (
        "." if ticked == total else f", {ticked} of them searched."), "", entry.address)
