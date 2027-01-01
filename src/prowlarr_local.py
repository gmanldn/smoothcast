"""The Prowlarr on the SmoothCast computer: found, connected and followed without typing (#10779).

Owner request, 1 January 2027: setting up one's own Prowlarr on one's own computer is
automatic. Nothing wider is: no network scan, no download, no choice of torrent sites.

What is read is Prowlarr's own ``config.xml``, in the folders its wiki documents
(wiki.servarr.com/prowlarr/appdata-directory and its Linux installation page; checked against
``AppFolderInfo.cs`` and ``ConfigFileProvider.cs``, 1 January 2027). It is read as the user
SmoothCast runs as, never with more rights, and its text is not trusted: any user of a Windows
computer may edit it. It only ever gives a port, a path and a key for *this* computer, through
the same checks as a typed address.

Turning it off, or removing it, is the host's decision and is kept: only a press connects again.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path
import stat
import sys
import threading
import time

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
_REFUSED = "Prowlarr did not accept that key. " + _KEY


class Unreadable(Exception):
    """Prowlarr's file is there, but this account may not read it, or it is not what it should be."""


@dataclass(frozen=True)
class Config:
    address: torznab.Address
    key: str = field(repr=False)


@dataclass(frozen=True)
class State:
    """What the last look found: a word, the page's sentence and next step, and where it is."""
    word: str = ""         # "", connected, off, removed, key, sites, trouble, stopped or missing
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
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(folder / "config.xml", flags)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        raise Unreadable from None
    try:
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise Unreadable
            raw = handle.read(MAX_CONFIG + 1)
        if len(raw) > MAX_CONFIG:
            raise Unreadable
        root = torznab.parse_xml(raw)
        if root.tag != "Config":
            raise Unreadable
        port = (root.findtext("Port") or str(PORT)).strip()
        path = (root.findtext("UrlBase") or "").strip().strip("/")
        if not (port.isascii() and port.isdigit() and 1 <= int(port[:6]) <= 65535):
            raise Unreadable
        # Plain http on this computer always works: Prowlarr keeps it open beside https.
        return Config(_here(int(port), f"/{path}" if path else ""), torznab.valid_key(root.findtext("ApiKey") or ""))
    except (OSError, ValueError):   # Fault is an OSError; neither is passed on, as both can quote the file
        raise Unreadable from None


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
    for at in dict.fromkeys([*(one.address for one in configs), *filter(None, [usual()])]):
        deadline = time.monotonic() + LOOK_SECONDS
        try:
            if found := indexers._bounded(lambda stopped: prowlarr.recognise(at, stopped, deadline), LOOK_SECONDS):  # noqa: B023 - waited for here
                return found
        except torznab.Fault:
            continue
    return None


# ---------------------------------------------------------------- the host's decision

class Choice:
    """Which entry was connected by itself, and whether the host sent it away. Holds no key or address."""

    def __init__(self, path: Path | None = None):
        self.path = path or indexers.Registry().path.with_name("automatic.json")

    def read(self) -> tuple[str, bool]:
        """``(entry, removed)``. Anything unreadable counts as removed: never connect on a guess."""
        try:
            with open(self.path, "rb") as handle:
                data = json.loads(handle.read(4096))
            if set(data) != {"schema", "id", "removed"} or data["schema"] != 1 or type(data["removed"]) is not bool \
                    or not isinstance(data["id"], str):
                raise ValueError
            return data["id"], data["removed"]
        except FileNotFoundError:
            return "", False
        except (OSError, ValueError, TypeError, RecursionError):
            return "", True

    def save(self, ident: str = "", *, removed: bool = False) -> None:
        if self.read() == (ident, removed) and self.path.exists():
            return
        try:
            write_private_json_atomic(self.path, {"schema": 1, "id": ident, "removed": removed})
        except OSError:
            raise OSError("Your choice about Prowlarr could not be saved on this computer, so nothing was changed.") from None


def is_here(entry: indexers.Indexer) -> bool:
    """A Prowlarr on this computer, however it was connected."""
    return entry.kind == "prowlarr" and (entry.address.host in ("localhost", "::1") or entry.address.host.startswith("127."))


def _same(one: torznab.Address, two: torznab.Address) -> bool:
    return (one.port, one.path) == (two.port, two.path)   # both are on this computer, by whichever name


def _ours(entries, ident: str, known: list[torznab.Address]):
    """The entry that stands for the Prowlarr here: the one we connected, one at a known address, or the first."""
    mine = [one for one in entries if is_here(one)]
    return next((one for one in mine if one.id == ident), None) \
        or next((one for one in mine if any(_same(one.address, at) for at in known)), None) or next(iter(mine), None)


# ---------------------------------------------------------------- looking

def look(registry: indexers.Registry | None = None, *, fresh: bool = True) -> State:
    """Find it, connect it, or follow a changed key or port. ``fresh`` also reads its sites again."""
    global _last
    if not _lock.acquire(timeout=WAIT_SECONDS if fresh else 0):
        return _last
    try:
        _last = _look(registry or indexers.Registry(), fresh)
    except OSError:   # the private list cannot be read or saved
        _last = State("trouble", "Prowlarr could not be connected, because this computer could not save it.",
                      "Check that the disk is not full, then press Check again.")
    finally:
        _lock.release()
    return _last


def tick() -> None:
    """The slow check. Costs one small file read while connected, and nothing at all once removed."""
    if not Choice().read()[1]:
        look(fresh=False)


def _look(registry: indexers.Registry, fresh: bool) -> State:
    choice = Choice()
    (ident, removed), (configs, hidden) = choice.read(), _configs()
    entry = _ours(registry.read(), ident, [one.address for one in configs])
    if entry is not None:
        if entry.on:   # switched off means left alone
            _follow(entry, entry.id == ident, configs, registry, fresh)
            if any(_same(entry.address, one.address) for one in configs):
                choice.save(entry.id)
        return State("connected" if entry.on else "off", address=entry.address)
    if removed:
        return State("removed") if configs or hidden or _answering(configs) else _missing()
    found: list[State] = []
    for one in configs:   # an old folder can be left behind, so the next is tried too
        if one.key and not (found and found[-1].word == "connected"):
            found.append(_connect(one.address, one.key, registry))
    best = min(found, key=lambda one: ("connected", "sites", "trouble", "key", "stopped").index(one.word), default=None)
    if best is not None and best.word != "stopped":
        return best
    if at := _answering(configs):
        return _needs_key(at)
    return best or (_stopped() if hidden or configs else _missing())


def _follow(entry, tracked: bool, configs: list[Config], registry, fresh: bool) -> None:
    """Use a changed key or port. The saved one stays until the new one has answered."""
    if not any(_same(entry.address, one.address) and entry.key == one.key for one in configs):
        for one in configs:
            if one.key and (tracked or _same(entry.address, one.address)) and _save(one.address, one.key, registry, entry)["ok"]:
                return
    if fresh:
        indexers._tested(entry, registry)


def _save(address: torznab.Address, key: str, registry, entry=None) -> dict:
    """The page's own "Test and save". A refusal is an answer here, not an error."""
    try:
        return indexers._saved({"kind": "prowlarr", "address": address.text, "key": key,
                                **({"id": entry.id, "name": entry.name} if entry else {})}, registry)
    except ValueError as refused:   # every connection is in use, or the entry was removed meanwhile
        return {"ok": False, "fault": "", "message": str(refused)}


def _connect(address: torznab.Address, key: str, registry) -> State:
    done = _save(address, key, registry)
    if done["ok"]:
        Choice().save(done["id"])
        return State("connected", address=address)
    fault = done["fault"]
    if fault == "key":
        return _needs_key(address)
    if fault == "all_off":
        return State("sites", "Prowlarr is on this computer, but its torrent sites are switched off there.",
                     "In Prowlarr, open Indexers and switch one on. Then press Check again.", address)
    if fault in _NO_SITES:
        return State("sites", f"Prowlarr is on this computer, but it has {_NO_SITES[fault]}.", _ADD, address)
    if fault == "connect":
        return _stopped()
    return State("trouble", "Prowlarr is on this computer, but could not be connected.", done["message"], address)


def _needs_key(address: torznab.Address) -> State:
    return State("key", "Prowlarr is on this computer, but SmoothCast needs its key.", _KEY, address)


def _stopped() -> State:
    return State("stopped", "Prowlarr is set up on this computer, but it is not answering.",
                 "Start Prowlarr, then press Check again.")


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
    ident, _ = Choice().read()
    Choice().save(ident)
    entry = _ours(registry.read(), ident, [])
    if entry is not None and not entry.on:
        indexers._set(registry, entry.id, on=True)
    if not typed:
        look(registry)
        return None
    with _lock:
        if entry is not None:   # its saved key stopped working, and there is no file to read the new one from
            done = _save(entry.address, typed, registry, entry)
            return None if done["ok"] else {"ok": False, "message": _REFUSED if done["fault"] == "key" else done["message"]}
        at = _last.address if _last.word == "key" else None
        if at is None:
            raise ValueError("Press Check again first.")
        found = _connect(at, typed, registry)
        if found.word == "key":
            return {"ok": False, "message": _REFUSED}
        _last = found
    return None


def change(body: object, registry: indexers.Registry | None = None) -> dict | None:
    """Every action of the Settings page on indexers; the ones about this computer are answered here."""
    registry = registry or indexers.Registry()
    action = body.get("action") if isinstance(body, dict) else None
    if isinstance(body, dict) and action in ("find", "connect") and set(body) <= ({"action", "key"} if action == "connect" else {"action"}):
        if action == "connect":
            return connect(body.get("key"), registry)
        look(registry)
        return None
    if isinstance(body, dict) and action == "remove" and any(
            is_here(one) for one in registry.read() if one.id == body.get("id")):
        Choice().save(removed=True)   # first, so that a failure to remember it also keeps the entry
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
    ident, removed = Choice().read()
    last = _last
    entry = _ours(entries, ident, [last.address] if last.address else [])
    if entry is None and last.word in ("connected", "off"):
        last = State("removed") if removed else State()
    if last.word == "removed":
        last = replace(last, text="Prowlarr is on this computer, but you removed it here.", step="Press Connect to use it again.")
    tone = {"connected": "good", "": "idle", "removed": "idle", "missing": "idle", "trouble": "bad"}.get(last.word, "todo")
    if entry is not None:
        row = next((one for one in rows if one["id"] == entry.id), {"tone": "idle", "state": ""})
        last = _connected(entry, row)
        tone = "todo" if last.word == "key" else row["tone"]
    name, part = _SYSTEMS.get(sys.platform, ("Linux", "linux"))
    return {"state": last.word, "tone": tone, "text": last.text, "step": last.step, "id": entry.id if entry else "",
            "open": last.address.text if last.address and last.word in ("sites", "key") else "",
            "get": f"{_SITE}#downloads-v3-{part}" if last.word == "missing" else "", "system": name}


def _connected(entry: indexers.Indexer, row: dict) -> State:
    if not entry.on:
        return State("off", "Prowlarr on this computer is turned off here.", "Press Turn on to search with it again.")
    if indexers.HEALTH.view(entry.id)[0] == "key":
        return State("key", "Prowlarr is on this computer, but it no longer accepts the saved key.", _KEY, entry.address)
    if row["tone"] != "good":
        return State("connected", row["state"], "", entry.address)
    total, ticked = len(entry.sites), sum(site.on for site in entry.sites)
    sites = indexers._count(total, "torrent site", "torrent sites")
    return State("connected", f"Prowlarr found on this computer and connected. {sites}" + (
        "." if ticked == total else f", {ticked} of them searched."), "", entry.address)
