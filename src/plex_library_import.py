"""Move a home from Plex in one go: who watched what, where they stopped, what they rated, and their lists.

``plan`` reads a copy of the Plex database and writes nothing. ``apply`` writes the plan in one
transaction, so all of it lands or none. ``undo`` puts back exactly what was there, except where
somebody has watched more since. Anything Plex had that does not arrive is named with the reason.
"""
from __future__ import annotations

import contextlib
import datetime
import json
import re
import secrets
import sqlite3
import tempfile
import time
import zipfile
import zlib
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import cache_policy
import config_read
import library_folders
import library_index_v2
import paths
import plex_library_db as plex
import sqlite_busy
import tv_apps_auth
import tv_apps_library
import tv_apps_store
from plex_library_db import PlexLibraryError, Seen
from plex_library_match import House, Match, Place, twins
from tv_apps_store import Play, Store

FAVOURITE_RATING = 10.0                         # five stars, and Plex's own heart on a song
KEEP_IMPORTS = 5                                # how many can still be undone
COUNTED = {"watched": "watched marks", "views": "views", "resume": "resume points", "ratings": "ratings",
           "favourites": "favourites", "playlists": "playlists", "playlist_items": "playlist entries",
           "collections": "collections", "collection_items": "collection entries"}
SCHEMA = (
    # What Plex last said about a file, so importing again never revives something changed here since.
    "CREATE TABLE IF NOT EXISTS plex_seen (user_id TEXT NOT NULL, item TEXT NOT NULL, rating REAL, said TEXT NOT NULL,"
    " PRIMARY KEY (user_id, item))",
    # A playlist (one person's) or collection (user_id empty). ``entries`` are what Item.saved_as gives.
    "CREATE TABLE IF NOT EXISTS lists (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, kind TEXT NOT NULL,"
    " name TEXT NOT NULL, entries TEXT NOT NULL, said TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS plex_imports (id TEXT PRIMARY KEY, at REAL NOT NULL, changes BLOB NOT NULL)",
)
_ITEM_ID = re.compile(r"[0-9a-f]{32}")
SHOWN = ("plays", "lists")                      # what a person would call a change
KEYS = {"users": ("id",), "plays": ("user_id", "item"), "plex_seen": ("user_id", "item"), "lists": ("id",)}


Tell = Callable[[str, "float | None"], None]    # what is happening now, and how far along it is from 0 to 1


def _quiet(_stage: str, _share: float | None) -> None:
    pass


@dataclass(frozen=True)
class Incoming:
    """What Plex says about one local file for one person."""
    position: float = 0.0
    played: bool = False
    count: int = 0
    last: float | None = None
    rating: float | None = None

    @property
    def favourite(self) -> bool:
        return self.rating is not None and self.rating >= FAVOURITE_RATING

    @property
    def said(self) -> str:
        return json.dumps([self.position, self.played, self.count, self.last, self.rating])


@dataclass(frozen=True)
class Fact:
    """One person's history with one Plex item, and the local files it belongs to."""
    seen: Seen
    item: plex.Item
    match: Match


@dataclass(frozen=True)
class HouseList:
    """A playlist or collection as this house keeps it."""
    id: str                                     # 32 lower-case hex digits, as every item id
    user_id: str                                # whose playlist; "" for a collection, which everybody sees
    kind: str                                   # Playlist | BoxSet
    name: str
    entries: tuple[str, ...]                    # Item.saved_as: a file's content key, or a series' id


@dataclass
class Plan:
    report: dict[str, Any]
    store: Store = field(repr=False)
    people: dict[str, str] = field(repr=False)                  # user id -> name
    incoming: dict[str, dict[str, Incoming]] = field(repr=False)   # user id -> content key -> what Plex says
    lists: list[HouseList] = field(repr=False)
    names: dict[str, str] = field(repr=False)                   # content key -> title, for the undo report


@dataclass
class Receipt:
    """Proof of one import. An empty ``id`` means there was nothing left to change."""
    id: str
    at: float
    changed: int
    store: Store = field(repr=False)
    items: dict[str, list[str]] = field(default_factory=dict, repr=False)      # user id -> the apps' ids of what changed


# -- planning ------------------------------------------------------------
def plan(source: Path | str, library: Any, store: Store, *, people: Mapping[str, str] | None = None,
         scratch: Path | None = None, tell: Tell = _quiet) -> Plan:
    """``library`` is the live indexer, the index file's path, or its rows. ``people`` names a Plex person
    (by name or account number) as somebody in this house; an empty name leaves them out. ``tell`` hears
    about progress, and stops the work by raising."""
    tell("reading", None)
    found = plex.read(Path(source), scratch)
    tell("matching", 0.0)
    house = House(_house_rows(library), twins(found.items.values(), plex.SHOW))
    if not house.count:
        raise PlexLibraryError("This house has no films or series yet. Add the folders in SmoothCast and let it "
                               "finish looking through them first.")
    finder = _Finder(found, house, library)
    chosen, rows = _people(found, store, people or {})
    by_account = {row["account"]: row for row in rows}
    report: dict[str, Any] = {
        "file": found.file, "newest": _date(max((s.last or 0 for s in found.seen), default=0)),
        "people": rows, "house": [user.name for user in store.users()], "in": Counter(), "out": Counter(), "how": Counter(), "unmatched": [], "kept": [],
        "items": {}, "derived": 0, "changes": 0, "notes": []}
    facts: dict[str, list[Fact]] = defaultdict(list)
    for number, seen in enumerate(found.seen):
        if number % 1000 == 0:
            tell("matching", number / len(found.seen))
        item, match = finder.by_guid(seen.guid)
        if item.kind in NO_FILE:                # Plex works these marks out from the episodes, which move
            if seen.rating is None:
                report["derived"] += 1
                continue
            seen = replace(seen, count=0, position=0.0, last=None)
        person = by_account[seen.account]
        _count(report["in"], person["in"], _amounts(seen))
        if person["id"]:
            facts[person["id"]].append(Fact(seen, item, match))
    names: dict[str, str] = {}
    incoming = {uid: _incoming(mine, names) for uid, mine in facts.items()}
    result = Plan(report, store, {}, incoming, [], names)
    _account_for(result, facts, {row["id"]: row for row in rows if row["id"]})
    _plan_lists(result, found, finder, by_account)
    result.people = {uid: name for uid, name in chosen.items()
                     if incoming.get(uid) or any(one.user_id == uid for one in result.lists)}
    codes = Counter(match.code or "matched" for item, match in finder.guids.values() if item.kind not in NO_FILE)
    report["items"] = {"exported": sum(codes.values()), "matched": codes["matched"], "ambiguous": codes["unclear"],
                       "unmatched": codes["absent"] + codes["different"]}
    if not found.seen:
        report["notes"].append("This copy holds no viewing history. If Plex was running when it was copied, the "
                               f"newest history is in the file {found.file}-wal: copy that too, beside this one.")
    if report["out"]["ratings"] > report["out"]["favourites"]:
        report["notes"].append("Ratings are saved, but the TV apps do not show them yet: 10 out of 10 shows as a "
                               "favourite, and those below 10 are only kept.")
    if result.lists:
        report["notes"].append("Playlists and collections are saved, but the TV apps do not show them yet.")
    for key in ("in", "out", "how"):
        report[key] = dict(report[key])
    return result


NO_FILE = (*plex.GROUPS, plex.PLAYLIST, plex.COLLECTION)
_ABOVE = {plex.SHOW: "series", plex.SEASON: "season", plex.ALBUM: "album"}


class _Finder:
    """What in this house a Plex item is: files, or for a series, season, album or artist its own id here."""

    def __init__(self, found: plex.PlexLibrary, house: House, library: Any) -> None:
        self._found, self._house, self._library = found, house, library
        self._items: dict[int, Match] = {}
        self._shelves: tv_apps_library.Snapshot | None = None
        self.guids: dict[str, tuple[plex.Item, Match]] = {}

    def by_guid(self, guid: str) -> tuple[plex.Item, Match]:
        if guid not in self.guids:
            self.guids[guid] = self._look(guid)
        return self.guids[guid]

    def _look(self, guid: str) -> tuple[plex.Item, Match]:
        """A guid can be in several Plex libraries; its files are all of theirs."""
        items = self._found.by_guid.get(guid)
        if not items:
            return plex.Item(0, guid, 0, gone=True), Match(code="absent", why="Plex no longer has it and kept only its id")
        results = [self.item(item) for item in items]
        places = {place.key: place for result in results for place in result.places}
        best = next((r for r in results if r.places), results[0])
        return items[0], replace(best, places=tuple(places.values()))

    def item(self, item: plex.Item) -> Match:
        if not item.id:                         # only its history is left, so it has no number to remember it by
            return self._house.match(item)
        if item.id not in self._items:
            self._items[item.id] = self._group(item) if item.kind in plex.GROUPS else self._house.match(item)
        return self._items[item.id]

    def _group(self, item: plex.Item) -> Match:
        """The one series here that holds this series' episodes; never one that merely shares its name."""
        keys = {place.key for leaf in self._leaves(item) for place in self.item(leaf).places}
        if not keys:
            return Match(code="absent", why="none of its episodes are here" if item.kind in (plex.SHOW, plex.SEASON)
                         else "none of its songs are here")
        if self._shelves is None:
            self._shelves = _shelves(self._library)
        here = [self._shelves.items[number] for number in map(tv_apps_library.file_id, keys)
                if number in self._shelves.items]
        if item.kind == plex.ARTIST:
            ids = {self._shelves.items[one.album].parent for one in here if one.album}
        else:
            ids = {getattr(one, _ABOVE[item.kind]) for one in here}
        if len(ids - {""}) != 1:
            return Match(code="unclear" if here else "hidden", why=f"its files are in {len(ids)} different places here"
                         if here else "its folder is not shared with the TV apps")
        return Match((Place(ids.pop()),), "episodes")

    def _leaves(self, item: plex.Item) -> Iterator[plex.Item]:
        for number in item.children:
            child = self._found.items[number]
            yield from self._leaves(child) if child.kind in plex.GROUPS else (child,)


def _shelves(library: Any) -> tv_apps_library.Snapshot:
    """This house as the TV apps see it, so a series gets the very id they use."""
    if hasattr(library, "snapshot_page"):
        return tv_apps_library.Library(lambda: library).snapshot()
    if not isinstance(library, (str, Path)):
        return tv_apps_library.Snapshot(library)
    raw = config_read.read_config(cache_policy.config_path())
    folders = {folder.id: folder for folder in library_folders.load(raw if isinstance(raw, dict) else {})}
    rows = [row for row in _index_file_rows(Path(library))
            if row["folder_id"] in folders and folders[row["folder_id"]].shared]
    return tv_apps_library.Snapshot(rows, lambda number: folders[number].label if number in folders else "")


def _house_rows(library: Any) -> Iterable[dict]:
    if isinstance(library, (str, Path)):
        return _index_file_rows(Path(library))
    if not hasattr(library, "snapshot_page"):
        return library

    def pages() -> Iterator[dict]:
        cursor = None
        while True:
            rows, cursor, _generation = library.snapshot_page(cursor)
            yield from rows
            if cursor is None:
                return
    return pages()


def _index_file_rows(path: Path) -> list[dict]:
    columns = library_index_v2.ENTRY_COLUMNS
    if not path.is_file():
        return []
    db = sqlite_busy.connect_bounded(f"{path.resolve().as_uri()}?mode=ro", "background", uri=True)
    try:
        return [dict(zip(columns, row)) for row in db.execute(f"SELECT {','.join(columns)} FROM entries")]
    except sqlite3.Error as exc:
        raise PlexLibraryError("This house's library could not be read. Open SmoothCast once, then try again.") from exc
    finally:
        db.close()


def _people(found: plex.PlexLibrary, store: Store, names: Mapping[str, str]) -> tuple[dict[str, str], list[dict]]:
    """Every Plex person with any history: who they are here, or why they are left out."""
    wanted = {str(key).strip().casefold(): value for key, value in names.items()}
    known = {user.id: user.name for user in store.users()}
    accounts = {str(n) for n in found.accounts} | {name.casefold() for name in found.accounts.values()}
    strangers = sorted(set(wanted) - accounts)
    if strangers:
        raise PlexLibraryError(f"Plex has nobody called {strangers[0]}. It has: "
                               + ", ".join(sorted(filter(None, found.accounts.values()))))
    chosen: dict[str, str] = {}
    rows: list[dict] = []
    busiest = Counter(seen.account for seen in found.seen)
    busiest.update(one.account for one in found.lists if one.account is not None)
    for account, _rows in busiest.most_common():
        plex_name = found.accounts.get(account, "")
        asked = wanted.get(str(account), wanted.get(plex_name.casefold(), plex_name) if plex_name else "")
        name = tv_apps_auth.clean_name(asked)
        uid, why = tv_apps_store.user_id(name) if name else "", ""
        if not name:
            why = "left out as you asked" if str(account) in wanted or plex_name else \
                f"Plex has no name for account {account}; say who it is to bring it across"
        elif uid in chosen:
            why = f"another Plex person is already coming across as {name}; give this one a different name"
        elif uid not in known and len(known) + sum(u not in known for u in chosen) >= tv_apps_store.MAX_USERS:
            why = f"this house already has {tv_apps_store.MAX_USERS} people, as many as it can hold"
        if not why:
            chosen[uid] = known.get(uid, name)
        rows.append({"account": account, "plex": plex_name, "house": "" if why else chosen[uid],
                     "id": "" if why else uid, "new": not why and uid not in known, "why": why,
                     "in": Counter(), "out": Counter()})
    return chosen, rows


def _amounts(seen: Seen) -> dict[str, int]:
    amounts = {"watched": int(seen.count > 0), "views": seen.count, "resume": int(seen.position > 0),
               "ratings": int(seen.rating is not None),
               "favourites": int(seen.rating is not None and seen.rating >= FAVOURITE_RATING)}
    return {name: amount for name, amount in amounts.items() if amount}


def _count(total: Counter, person: Counter, amounts: dict[str, int]) -> None:
    total.update(amounts)
    person.update(amounts)


def _inside(position: float, place: Place) -> float:
    """Where in this file a Plex position falls; Plex counts through all the parts of a film in one go."""
    here = position - place.starts
    if position <= 0 or here < 0 or (place.length is not None and here >= place.length):
        return 0.0
    return 0.0 if place.local and here >= place.local else round(here, 3)


def _incoming(facts: list[Fact], names: dict[str, str]) -> dict[str, Incoming]:
    """Fold everything Plex says about the same local file into one answer."""
    by_file: dict[str, list[tuple[Fact, Place]]] = defaultdict(list)
    for fact in facts:
        for place in fact.match.places:
            by_file[place.key].append((fact, place))
            names.setdefault(place.key, fact.item.name)
    result = {}
    for key, claims in by_file.items():
        views: dict[tuple, int] = {}
        for fact, _place in claims:
            episode = (fact.item.season, fact.item.episode)
            views[episode] = max(views.get(episode, 0), fact.seen.count)
        holds = next((place.holds for _fact, place in claims if place.holds), frozenset())
        # A file with two episodes is watched only when both are; two copies of one film are one film.
        count = min(views.get(episode, 0) for episode in holds) if holds else max(views.values())
        newest, place = max(claims, key=lambda claim: claim[0].seen.last or 0)
        ratings = [fact.seen.rating for fact, _place in claims if fact.seen.rating is not None]
        said = Incoming(_inside(newest.seen.position, place), count > 0, count, newest.seen.last,
                        max(ratings, default=None))
        if said.position or said.played or said.rating is not None:
            result[key] = said
    return result


def merge(local: Play | None, said: Incoming, before: str | None, key: str = "") -> Play | None:
    """What this person's record becomes. ``before`` is what Plex said at the last import, if there was one."""
    if before == said.said:
        return local
    touched = local is not None and local == Play(local.item)      # blank on purpose: marked unwatched here
    local = local or Play(key)
    told = json.loads(before) if before else None
    dated = local.last is not None
    fresh = not dated and not touched and not (local.position or local.played or local.count)
    newer = dated and said.last is not None and said.last > (local.last or 0)
    take = (fresh or newer) and bool(said.position or said.played)
    cleared = touched or (dated and not take and not (local.played or local.position))
    unliked = bool(told and (told[4] or 0) >= FAVOURITE_RATING)                # already offered, and not kept
    return replace(local, position=said.position if take else local.position, last=said.last if take else local.last,
                   played=local.played or (said.played and not cleared),
                   count=local.count if cleared else max(local.count, said.count),
                   favourite=local.favourite or (said.favourite and not unliked))


def _changed(before: Play | None, after: Play | None) -> bool:
    return after is not None and after != (before or Play(after.item))


def _account_for(made: Plan, facts: dict[str, list[Fact]], rows: dict[str, dict]) -> None:
    """Fill in what arrives, and name everything that does not."""
    report = made.report
    for uid, mine in facts.items():
        with made.store.transaction(write=False) as db:
            said_before = _told(db, uid)
        plays, incoming = made.store.plays(uid), made.incoming[uid]
        after = {key: merge(plays.get(key), said, said_before.get(key), key) for key, said in incoming.items()}
        report["changes"] += sum(_changed(plays.get(key), play) for key, play in after.items())
        for fact in mine:
            amounts = _amounts(fact.seen)
            lost, code, why = _lost(fact, amounts, incoming, after)
            _count(report["out"], rows[uid]["out"], {n: a - lost.get(n, 0) for n, a in amounts.items()
                                                     if a > lost.get(n, 0)})
            if fact.match.places:
                report["how"][fact.match.how] += 1
            if lost:
                report["kept" if fact.match.places else "unmatched"].append({"person": rows[uid]["house"], "name": fact.item.name,
                                      "kind": plex.KINDS.get(fact.item.kind, "Video"), "lost": lost,
                                      "position": fact.seen.position, "rating": fact.seen.rating,
                                      "code": code, "why": why})


def _lost(fact: Fact, amounts: dict[str, int], incoming: dict[str, Incoming], after: dict[str, Play | None]
          ) -> tuple[dict[str, int], str, str]:
    """(what does not arrive, code, reason)."""
    if fact.item.kind in (plex.PLAYLIST, plex.COLLECTION):
        return amounts, "absent", "a rating of a playlist or collection has no place here"
    places = fact.match.places
    if not places:
        return amounts, fact.match.code, fact.match.why
    plays = [after.get(place.key) or Play(place.key) for place in places]
    said = [incoming.get(place.key, Incoming()) for place in places]
    lost, reasons = {}, []
    if amounts.get("watched") and not all(play.played for play in plays):
        lost["watched"] = 1
        reasons.append(("shared", "its file holds more than one episode, and not all of them are watched")
                       if not all(one.played for one in said) else ("newer", "it was marked unwatched here later"))
    if amounts.get("views") and min(play.count for play in plays) < fact.seen.count:
        lost["views"] = fact.seen.count - min(play.count for play in plays)
    if amounts.get("resume"):
        wanted = [_inside(fact.seen.position, place) for place in places]
        if not any(want and play.position == want for want, play in zip(wanted, plays)):
            lost["resume"] = 1
            if not any(wanted):
                reasons.append(("length", "the place is past the end of the file here"))
            elif not any(want and one.position == want for want, one in zip(wanted, said)):
                reasons.append(("shared", "another episode or copy in the same file was played later"))
            else:
                reasons.append(("newer", "this house has newer progress"))
    if amounts.get("favourites") and not all(play.favourite for play in plays):
        lost["favourites"] = 1
        reasons.append(("newer", "it was taken off the favourites here"))
    code = reasons[0][0] if reasons else "newer"
    return lost, code, "; ".join(why for _code, why in reasons) or "this house counted differently"


def _plan_lists(made: Plan, found: plex.PlexLibrary, finder: _Finder, people: dict[int, dict]) -> None:
    with made.store.transaction(write=False) as db:
        kept = _kept_lists(db)
    for one in found.lists:
        person = people.get(one.account, {}) if one.account is not None else {}
        what = "playlist" if one.kind == plex.PLAYLIST else "collection"
        amounts = {f"{what}s": 1}
        if one.members and not one.smart:
            amounts[f"{what}_items"] = len(one.members)
        _count(made.report["in"], person.get("in", Counter()), amounts)
        if not person or person["id"]:          # else left out, with the reason beside the person's name
            _plan_list(made, found, finder, one, person, kept, what, amounts)


def _plan_list(made: Plan, found: plex.PlexLibrary, finder: _Finder, one: plex.ItemList, person: dict,
               kept: dict[str, dict[str, str]], what: str, amounts: dict[str, int]) -> None:
    """Carry one playlist or collection in its own order, naming every entry that has nothing here."""
    report, kind = made.report, plex.KINDS[one.kind]

    def lose(lost: dict[str, int], name: str, code: str, why: str, where: str = "unmatched") -> None:
        report[where].append({"person": person.get("house", ""), "name": name, "kind": kind, "list": one.name,
                              "lost": lost, "code": code, "why": why})
    if one.smart:
        return lose(amounts, one.name, "smart", "it is a rule Plex fills in by itself, not a list")
    if not one.members or (what == "playlist" and not person):
        return lose(amounts, one.name, "absent", "Plex does not say whose it is" if one.members else "it is empty")
    entries: list[str] = []
    arrived = 0
    for number in one.members:
        item = found.items.get(number)
        match = finder.item(item) if item else Match(code="absent", why="Plex no longer has it")
        if match.places:
            entries += _first_version(match.places)
            arrived += 1
        else:
            lose({f"{what}_items": 1}, item.name if item else "An item", match.code, match.why)
    if not entries:
        return lose({f"{what}s": 1}, one.name, "absent", "nothing in it is here")
    uid = person.get("id", "")
    mine = HouseList(tv_apps_library.item_id(kind, f"{uid}\0{one.guid}"), uid, kind, one.name, tuple(entries))
    carried = {f"{what}s": 1, f"{what}_items": arrived}
    if _edited(kept.get(mine.id)):
        return lose(carried, one.name, "newer", "it was changed here", "kept")
    made.lists.append(mine)
    report["changes"] += _list_row(mine) != kept.get(mine.id)
    _count(report["out"], person.get("out", Counter()), carried)


def _first_version(places: tuple[Place, ...]) -> Iterator[str]:
    """One entry plays one copy: the parts of its first version, in order."""
    reached = -1.0
    for place in places:
        if place.starts <= reached:
            return
        reached = place.starts
        yield place.key


def _list_row(one: HouseList) -> dict[str, str]:
    entries = json.dumps(one.entries)
    return {"user_id": one.user_id, "kind": one.kind, "name": one.name, "entries": entries,
            "said": json.dumps([one.name, entries])}


def _edited(row: dict[str, str] | None) -> bool:
    return row is not None and row["said"] != json.dumps([row["name"], row["entries"]])


def _kept_lists(db: sqlite3.Connection) -> dict[str, dict[str, str]]:
    columns = ("user_id", "kind", "name", "entries", "said")
    if not _has_table(db, "lists"):
        return {}
    return {number: dict(zip(columns, row)) for number, *row in
            db.execute(f"SELECT id,{','.join(columns)} FROM lists")}


def lists(store: Store, uid: str) -> list[HouseList]:
    """This person's playlists and the house's collections, by name."""
    with store.transaction(write=False) as db:
        kept = _kept_lists(db)
    return sorted((HouseList(number, row["user_id"], row["kind"], row["name"], tuple(json.loads(row["entries"])))
                   for number, row in kept.items() if row["user_id"] in ("", uid)),
                  key=lambda one: (one.kind, one.name.casefold(), one.id))


def _date(at: float) -> str | None:
    return datetime.datetime.fromtimestamp(at, datetime.timezone.utc).date().isoformat() if at else None


# -- writing -------------------------------------------------------------
@contextlib.contextmanager
def _transaction(store: Store) -> Iterator[sqlite3.Connection]:
    """All of an import or none of it."""
    try:
        with store.transaction() as db:
            yield db
    except sqlite3.OperationalError as exc:
        raise PlexLibraryError(f"Nothing was changed: the house's records could not be written ({exc})") from exc


def _has_table(db: sqlite3.Connection, name: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _told(db: sqlite3.Connection, uid: str) -> dict[str, str]:
    if not _has_table(db, "plex_seen"):
        return {}
    return dict(db.execute("SELECT item, said FROM plex_seen WHERE user_id=?", (uid,)))


class _Nothing(Exception):
    """Leaves the transaction without writing."""


def apply(made: Plan) -> Receipt:
    """Write the plan. The house's records are read again here, so nothing watched since is lost."""
    now = time.time()
    receipt = Receipt(secrets.token_hex(8), now, 0, made.store)
    try:
        with _transaction(made.store) as db:
            for statement in SCHEMA:
                db.execute(statement)
            changes = _changes(made, db, now)
            if not changes:
                raise _Nothing
            _write(db, changes)
            receipt.items = _app_ids(changes)
            receipt.changed = sum(table in SHOWN for table, *_rest in changes)
            text = json.dumps({"changed": receipt.changed, "names": made.names, "people": made.people,
                               "changes": changes}, separators=(",", ":"))
            db.execute("INSERT INTO plex_imports VALUES (?,?,?)", (receipt.id, now, zlib.compress(text.encode(), 1)))
            db.execute("DELETE FROM plex_imports WHERE id NOT IN "
                       "(SELECT id FROM plex_imports ORDER BY at DESC, rowid DESC LIMIT ?)", (KEEP_IMPORTS,))
    except _Nothing:
        return Receipt("", now, 0, made.store)
    return receipt


Change = tuple[str, tuple, "dict[str, Any] | None", dict[str, Any]]     # table, key, columns before, columns after


def _changes(made: Plan, db: sqlite3.Connection, now: float) -> list[Change]:
    changes: list[Change] = []
    known = {row[0] for row in db.execute("SELECT id FROM users")}
    for uid, name in made.people.items():
        incoming = made.incoming.get(uid, {})
        if uid not in known:
            known.add(uid)
            if len(known) > tv_apps_store.MAX_USERS:
                raise PlexLibraryError("Nothing was changed: this house has as many people as it can hold")
            changes.append(("users", (uid,), None, {"name": name, "folded": name.casefold(), "created": now,
                                                    "seen": now}))
        plays, told = made.store.plays(uid), _told(db, uid)
        for key, said in incoming.items():
            local, before = plays.get(key), told.get(key)
            after = merge(local, said, before, key)
            if after is not None and _changed(local, after):
                new, old = _columns(after), _columns(local) if local else None
                if old:                         # touch only what differs, so undo does too
                    new = {name_: value for name_, value in new.items() if value != old[name_]}
                    old = {name_: old[name_] for name_ in new}
                changes.append(("plays", (uid, key), old, new))
            if before != said.said:
                changes.append(("plex_seen", (uid, key),
                                None if before is None else {"rating": json.loads(before)[4], "said": before},
                                {"rating": said.rating, "said": said.said}))
    kept = _kept_lists(db)
    for one in made.lists:
        now_, then = _list_row(one), kept.get(one.id)
        if now_ != then and not _edited(then):
            changes.append(("lists", (one.id,), then, now_))
    return changes


def _app_ids(changes: Iterable[Any]) -> dict[str, list[str]]:
    """Whose items changed, by the ids the TV apps use, so that apps already open can be told."""
    found: dict[str, list[str]] = defaultdict(list)
    for table, key, *_rest in changes:
        if table == "plays":                    # a series is kept under its own id, a file under its content key
            found[key[0]].append(key[1] if _ITEM_ID.fullmatch(key[1]) else tv_apps_library.file_id(key[1]))
    return dict(found)


def _columns(play: Play) -> dict[str, Any]:
    return {"position": float(play.position), "played": int(play.played), "count": play.count,
            "favourite": int(play.favourite), "last": play.last, "audio": play.audio, "subtitle": play.subtitle}


def _write(db: sqlite3.Connection, changes: Iterable[Change]) -> None:
    groups: dict[tuple, list[tuple]] = defaultdict(list)
    for table, key, before, after in changes:
        groups[table, before is None, tuple(after)].append((*after.values(), *key))
    for (table, new, columns), rows in groups.items():
        if new:
            fields = (*columns, *KEYS[table])
            db.executemany(f"INSERT INTO {table}({','.join(fields)}) VALUES ({','.join('?' * len(fields))})", rows)
        else:
            db.executemany(f"UPDATE {table} SET {','.join(f'{c}=?' for c in columns)} WHERE {_where(table)}", rows)


def _where(table: str) -> str:
    return " AND ".join(f"{column}=?" for column in KEYS[table])


# -- undoing -------------------------------------------------------------
def receipts(store: Store) -> list[Receipt]:
    """Imports that can still be undone, newest first."""
    with store.transaction(write=False) as db:
        if not _has_table(db, "plex_imports"):
            return []
        rows = db.execute("SELECT id, at, changes FROM plex_imports ORDER BY at DESC, rowid DESC").fetchall()
    return [Receipt(number, at, json.loads(zlib.decompress(changes))["changed"], store) for number, at, changes in rows]


def undo(receipt: Receipt) -> dict[str, Any]:
    """Put back what the import changed. Records changed again since are newer, so they stay and are named."""
    if not receipt.id:
        return {"restored": 0, "kept": [], "items": {}}
    with _transaction(receipt.store) as db:
        row = db.execute("SELECT changes FROM plex_imports WHERE id=?", (receipt.id,)).fetchone() \
            if _has_table(db, "plex_imports") else None
        if row is None:
            raise PlexLibraryError("That import was already undone, or is too old to undo")
        journal = json.loads(zlib.decompress(row[0]))
        restored, kept, back = 0, [], []
        for table, key, before, after in reversed(journal["changes"]):
            done = _restore(db, table, key, before, after)
            restored += done and table in SHOWN
            if done:
                back.append((table, key))
            if not done and table in SHOWN:
                uid = key[0] if table == "plays" else after["user_id"]
                kept.append({"person": journal["people"].get(uid, ""),
                             "name": journal["names"].get(key[-1]) or after.get("name", "")})
        db.execute("DELETE FROM plex_imports WHERE id=?", (receipt.id,))
    return {"restored": restored, "kept": kept, "items": _app_ids(back)}


def _restore(db: sqlite3.Connection, table: str, key: list, before: dict | None, after: dict) -> bool:
    where = _where(table)
    current = db.execute(f"SELECT {','.join(after)} FROM {table} WHERE {where}", key).fetchone()
    if current is None or list(current) != list(after.values()):
        return False
    if before is not None:
        db.execute(f"UPDATE {table} SET {','.join(f'{c}=?' for c in before)} WHERE {where}", (*before.values(), *key))
    elif table != "users" or not any(db.execute(f"SELECT 1 FROM {other} WHERE user_id=? LIMIT 1", key).fetchone()
                                     for other in ("plays", "tokens", "prefs", "plex_seen", "lists")):
        db.execute(f"DELETE FROM {table} WHERE {where}", key)
    return True


# -- command line and web upload -----------------------------------------
def is_library(source: Path) -> bool:
    """Whether this is a Plex database (or a zip or folder of one) and not an export file."""
    if source.is_dir():
        return True
    if not source.is_file():
        return False
    with open(source, "rb") as handle:
        return handle.read(16) == b"SQLite format 3\0" or source.name.lower().endswith(".db") \
            or zipfile.is_zipfile(source)


@contextlib.contextmanager
def _open_store(*, writing: bool) -> Iterator[Store]:
    """This computer's records; a preview before there are any uses empty ones and leaves no trace."""
    path = paths.state_dir() / "tv-apps.sqlite3"
    with tempfile.TemporaryDirectory(prefix="sc-plex-") as scratch:
        store = Store(path if writing or path.exists() else Path(scratch) / path.name)
        try:
            yield store
        finally:
            store.close()


def run(source: Path, *, apply_changes: bool = False, people: Mapping[str, str] | None = None,
        scratch: Path | None = None, tell: Tell = _quiet) -> tuple[dict[str, Any], Receipt | None]:
    """Plan, and on request apply, against this computer's own library and records."""
    with _open_store(writing=apply_changes) as store:
        made = plan(source, library_index_v2.DEFAULT_DB, store, people=people, scratch=scratch, tell=tell)
        if not apply_changes:
            return made.report, None
        tell("writing", None)
        return made.report, apply(made)


def last() -> Receipt | None:
    """The import that ``undo_last`` would take back."""
    if not (paths.state_dir() / "tv-apps.sqlite3").exists():
        return None
    with _open_store(writing=False) as store:
        return next(iter(receipts(store)), None)


def undo_last() -> dict[str, Any]:
    with _open_store(writing=False) as store:
        made = receipts(store)
        if not made:
            raise PlexLibraryError("There is no Plex import to undo")
        return undo(made[0])


def summary(report: dict[str, Any]) -> Iterator[str]:
    """The report in plain lines."""
    def amounts(row: Mapping[str, Any]) -> str:
        return ", ".join(f"{row['out'].get(name, 0)} of {row['in'][name]} {word}" for name, word in COUNTED.items()
                         if row["in"].get(name)) or "nothing to bring"
    yield f"{report['file']}, last used {report['newest'] or 'never'}"
    for row in report["people"]:
        who = row["plex"] or f"account {row['account']}"
        yield f"{who}: {row['why']}" if row["why"] else \
            f"{who} -> {row['house']}{' (new here)' if row['new'] else ''}: {amounts(row)}"
    yield f"Everyone: {amounts(report)}"
    for title, name in (("Not found here", "unmatched"), ("Not carried in full", "kept")):
        if report[name]:
            yield f"{title}: {len(report[name])}"
            for row in report[name]:
                place = f" (in {row['list']})" if row.get("list", row["name"]) != row["name"] else ""
                yield f"  {row['person'] or 'House'}: {row['name']}{place}: {row['why']}"
    yield from report["notes"]
