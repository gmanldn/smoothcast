"""Move a home from Plex in one go: who watched what, where they stopped, and what they rated.

``plan`` reads a copy of the Plex database and writes nothing. ``apply`` writes the plan in one
transaction, so all of it lands or none. ``undo`` puts back exactly what was there, except where
somebody has watched more since. Anything Plex had that does not arrive is named with the reason.
"""
from __future__ import annotations

import contextlib
import datetime
import json
import secrets
import sqlite3
import time
import zipfile
import zlib
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import library_index_v2
import paths
import plex_library_db as plex
import sqlite_busy
import tv_apps_auth
import tv_apps_store
from plex_library_db import PlexLibraryError, Seen
from plex_library_match import House, Match, Place, twins
from tv_apps_store import Play, Store

FAVOURITE_RATING = 10.0                         # five stars, and Plex's own heart on a song
KEEP_IMPORTS = 5                                # how many can still be undone
COUNTED = ("watched", "views", "resume", "ratings", "favourites")
SCHEMA = (
    # What Plex last said about a file, so importing again never revives something changed here since.
    "CREATE TABLE IF NOT EXISTS plex_seen (user_id TEXT NOT NULL, item TEXT NOT NULL, rating REAL, said TEXT NOT NULL,"
    " PRIMARY KEY (user_id, item))",
    "CREATE TABLE IF NOT EXISTS plex_imports (id TEXT PRIMARY KEY, at REAL NOT NULL, changes BLOB NOT NULL)",
)
KEYS = {"users": ("id",), "plays": ("user_id", "item"), "plex_seen": ("user_id", "item")}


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


@dataclass
class Plan:
    report: dict[str, Any]
    store: Store = field(repr=False)
    people: dict[str, str] = field(repr=False)                  # user id -> name
    incoming: dict[str, dict[str, Incoming]] = field(repr=False)   # user id -> content key -> what Plex says
    names: dict[str, str] = field(repr=False)                   # content key -> title, for the undo report


@dataclass
class Receipt:
    """Proof of one import. An empty ``id`` means there was nothing left to change."""
    id: str
    at: float
    changed: int
    store: Store = field(repr=False)


# -- planning ------------------------------------------------------------
def plan(source: Path | str, library: Any, store: Store, *, people: Mapping[str, str] | None = None) -> Plan:
    """``library`` is the live indexer, the index file's path, or its rows. ``people`` names a Plex person
    (by name or account number) as somebody in this house; an empty name leaves them out."""
    found = plex.read(Path(source))
    house = House(_house_rows(library), twins(found.items.values(), plex.SHOW))
    if not house.count:
        raise PlexLibraryError("This house has no films or series yet. Add the folders in SmoothCast and let it "
                               "finish looking through them first.")
    chosen, rows = _people(found, store, people or {})
    by_account = {row["account"]: row for row in rows}
    matches: dict[str, tuple[plex.Item, Match]] = {}
    report: dict[str, Any] = {
        "file": found.file, "newest": _date(max((s.last or 0 for s in found.seen), default=0)),
        "people": rows, "in": Counter(), "out": Counter(), "how": Counter(), "unmatched": [], "kept": [],
        "later": [], "items": {}, "derived": 0, "changes": 0, "notes": []}
    facts: dict[str, list[Fact]] = defaultdict(list)
    for seen in found.seen:
        if seen.guid not in matches:
            matches[seen.guid] = _match(found, house, seen.guid)
        item, match = matches[seen.guid]
        if item.kind in (*plex.GROUPS, plex.PLAYLIST, plex.COLLECTION) and seen.rating is None:
            report["derived"] += 1              # Plex works these marks out from the episodes, which move
            continue
        person = by_account[seen.account]
        _count(report["in"], person["in"], _amounts(seen, item))
        if person["id"]:
            facts[person["id"]].append(Fact(seen, item, match))
    names: dict[str, str] = {}
    incoming = {uid: _incoming(mine, names) for uid, mine in facts.items()}
    result = Plan(report, store, {uid: chosen[uid] for uid in facts}, incoming, names)
    _account_for(result, facts, {row["id"]: row for row in rows if row["id"]})
    if not found.seen:
        report["notes"].append("This copy holds no viewing history. If Plex was running when it was copied, the "
                               f"newest history is in the file {found.file}-wal: copy that too, beside this one.")
    codes = Counter(match.code or "matched" for item, match in matches.values()
                    if item.kind not in (*plex.GROUPS, plex.PLAYLIST, plex.COLLECTION))
    report["items"] = {"exported": sum(codes.values()), "matched": codes["matched"], "ambiguous": codes["unclear"],
                       "unmatched": codes["absent"] + codes["different"]}
    for key in ("in", "out", "how"):
        report[key] = dict(report[key])
    return result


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


def _match(found: plex.PlexLibrary, house: House, guid: str) -> tuple[plex.Item, Match]:
    """A guid can be in several Plex libraries; its files are all of theirs."""
    items = found.by_guid.get(guid)
    if not items:
        return plex.Item(0, guid, 0, gone=True), Match(code="absent", why="Plex no longer has it and kept only its id")
    results = [house.match(item) for item in items if item.kind not in plex.GROUPS] or [Match()]
    places = {place.key: place for result in results for place in result.places}
    best = next((r for r in results if r.places), results[0])
    return items[0], replace(best, places=tuple(places.values()))


def _amounts(seen: Seen, item: plex.Item) -> dict[str, int]:
    marks = item.kind not in (*plex.GROUPS, plex.PLAYLIST, plex.COLLECTION)
    amounts = {"watched": int(marks and seen.count > 0), "views": seen.count if marks else 0,
               "resume": int(marks and seen.position > 0), "ratings": int(seen.rating is not None),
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


def merge(local: Play, said: Incoming, before: str | None) -> Play:
    """What this person's record becomes. ``before`` is what Plex said at the last import, if there was one."""
    if before == said.said:
        return local
    told = json.loads(before) if before else None
    dated = local.last is not None
    fresh = not dated and not (local.position or local.played or local.count)
    newer = dated and said.last is not None and said.last > (local.last or 0)
    take = (fresh or newer) and bool(said.position or said.played)
    cleared = dated and not take and not (local.played or local.position)      # marked unwatched here, later
    unliked = bool(told and (told[4] or 0) >= FAVOURITE_RATING)                # already offered, and not kept
    return replace(local, position=said.position if take else local.position, last=said.last if take else local.last,
                   played=local.played or (said.played and not cleared),
                   count=local.count if cleared else max(local.count, said.count),
                   favourite=local.favourite or (said.favourite and not unliked))


def _account_for(made: Plan, facts: dict[str, list[Fact]], rows: dict[str, dict]) -> None:
    """Fill in what arrives, and name everything that does not."""
    report = made.report
    for uid, mine in facts.items():
        said_before = _told(made.store, uid)
        plays, incoming = made.store.plays(uid), made.incoming[uid]
        after = {key: merge(plays.get(key, Play(key)), said, said_before.get(key)) for key, said in incoming.items()}
        report["changes"] += sum(after[key] != plays.get(key, Play(key)) for key in after)
        for fact in mine:
            amounts = _amounts(fact.seen, fact.item)
            lost, code, why, where = _lost(fact, amounts, incoming, after)
            _count(report["out"], rows[uid]["out"], {n: a - lost.get(n, 0) for n, a in amounts.items()
                                                     if a > lost.get(n, 0)})
            if fact.match.places:
                report["how"][fact.match.how] += 1
            if lost:
                report[where].append({"person": rows[uid]["house"], "name": fact.item.name,
                                      "kind": plex.KINDS.get(fact.item.kind, "Video"), "lost": lost,
                                      "position": fact.seen.position, "rating": fact.seen.rating,
                                      "code": code, "why": why})


def _lost(fact: Fact, amounts: dict[str, int], incoming: dict[str, Incoming], after: dict[str, Play]
          ) -> tuple[dict[str, int], str, str, str]:
    """(what does not arrive, code, reason, which list of the report it goes in)."""
    if fact.item.kind in plex.GROUPS:
        return amounts, "later", "kept for later: ratings of a whole series, season or album", "later"
    if fact.item.kind in (plex.PLAYLIST, plex.COLLECTION):
        return amounts, "later", "kept for later: ratings of a playlist or collection", "later"
    places = fact.match.places
    if not places:
        return amounts, fact.match.code, fact.match.why, "unmatched"
    plays = [after.get(place.key, Play(place.key)) for place in places]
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
    return lost, code, "; ".join(why for _code, why in reasons) or "this house counted differently", "kept"


def _date(at: float) -> str | None:
    return datetime.datetime.fromtimestamp(at, datetime.timezone.utc).date().isoformat() if at else None


# -- writing -------------------------------------------------------------
@contextlib.contextmanager
def _transaction(store: Store) -> Iterator[sqlite3.Connection]:
    """All of an import or none of it. The store's own methods each commit, so they cannot be used inside."""
    try:
        with store._lock, store._db as db:      # commits at the end, rolls back on any error
            db.execute("BEGIN IMMEDIATE")
            yield db
    except sqlite3.OperationalError as exc:
        raise PlexLibraryError(f"Nothing was changed: the house's records could not be written ({exc})") from exc


def _has_table(db: sqlite3.Connection, name: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _told(store: Store, uid: str) -> dict[str, str]:
    with store._lock:
        if not _has_table(store._db, "plex_seen"):
            return {}
        return dict(store._db.execute("SELECT item, said FROM plex_seen WHERE user_id=?", (uid,)))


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
            receipt.changed = sum(table == "plays" for table, *_rest in changes)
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
        incoming = made.incoming[uid]
        if not incoming:
            continue
        if uid not in known:
            known.add(uid)
            if len(known) > tv_apps_store.MAX_USERS:
                raise PlexLibraryError("Nothing was changed: this house has as many people as it can hold")
            changes.append(("users", (uid,), None, {"name": name, "folded": name.casefold(), "created": now,
                                                    "seen": now}))
        plays, told = made.store.plays(uid), _told(made.store, uid)
        for key, said in incoming.items():
            local, before = plays.get(key), told.get(key)
            after = merge(local or Play(key), said, before)
            if after != (local or Play(key)):
                new, old = _columns(after), _columns(local) if local else None
                if old:                         # touch only what differs, so undo does too
                    new = {name_: value for name_, value in new.items() if value != old[name_]}
                    old = {name_: old[name_] for name_ in new}
                changes.append(("plays", (uid, key), old, new))
            if before != said.said:
                changes.append(("plex_seen", (uid, key),
                                None if before is None else {"rating": json.loads(before)[4], "said": before},
                                {"rating": said.rating, "said": said.said}))
    return changes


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
    with store._lock:
        if not _has_table(store._db, "plex_imports"):
            return []
        rows = store._db.execute("SELECT id, at, changes FROM plex_imports ORDER BY at DESC, rowid DESC").fetchall()
    return [Receipt(number, at, json.loads(zlib.decompress(changes))["changed"], store) for number, at, changes in rows]


def undo(receipt: Receipt) -> dict[str, Any]:
    """Put back what the import changed. Records changed again since are newer, so they stay and are named."""
    if not receipt.id:
        return {"restored": 0, "kept": []}
    with _transaction(receipt.store) as db:
        row = db.execute("SELECT changes FROM plex_imports WHERE id=?", (receipt.id,)).fetchone() \
            if _has_table(db, "plex_imports") else None
        if row is None:
            raise PlexLibraryError("That import was already undone, or is too old to undo")
        journal = json.loads(zlib.decompress(row[0]))
        restored, kept = 0, []
        for table, key, before, after in reversed(journal["changes"]):
            done = _restore(db, table, key, before, after)
            restored += done and table == "plays"
            if not done and table == "plays":
                kept.append({"person": journal["people"][key[0]], "name": journal["names"].get(key[1], "")})
        db.execute("DELETE FROM plex_imports WHERE id=?", (receipt.id,))
    return {"restored": restored, "kept": kept}


def _restore(db: sqlite3.Connection, table: str, key: list, before: dict | None, after: dict) -> bool:
    where = _where(table)
    current = db.execute(f"SELECT {','.join(after)} FROM {table} WHERE {where}", key).fetchone()
    if current is None or list(current) != list(after.values()):
        return False
    if before is not None:
        db.execute(f"UPDATE {table} SET {','.join(f'{c}=?' for c in before)} WHERE {where}", (*before.values(), *key))
    elif table != "users" or not any(db.execute(f"SELECT 1 FROM {other} WHERE user_id=? LIMIT 1", key).fetchone()
                                     for other in ("plays", "tokens", "prefs", "plex_seen")):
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
def _open_store() -> Iterator[Store]:
    store = Store(paths.state_dir() / "tv-apps.sqlite3")
    try:
        yield store
    finally:
        store.close()


def run(source: Path, *, apply_changes: bool = False, people: Mapping[str, str] | None = None
        ) -> tuple[dict[str, Any], Receipt | None]:
    """Plan, and on request apply, against this computer's own library and records."""
    with _open_store() as store:
        made = plan(source, library_index_v2.DEFAULT_DB, store, people=people)
        return made.report, apply(made) if apply_changes else None


def undo_last() -> dict[str, Any]:
    with _open_store() as store:
        made = receipts(store)
        if not made:
            raise PlexLibraryError("There is no Plex import to undo")
        return undo(made[0])


def summary(report: dict[str, Any]) -> Iterator[str]:
    """The report in plain lines."""
    def amounts(row: Mapping[str, Any]) -> str:
        return ", ".join(f"{row['out'].get(name, 0)} of {row['in'][name]} {word}" for name, word in
                         zip(COUNTED, ("watched marks", "views", "resume points", "ratings", "favourites"))
                         if row["in"].get(name)) or "nothing to bring"
    yield f"{report['file']}, last used {report['newest'] or 'never'}"
    for row in report["people"]:
        who = row["plex"] or f"account {row['account']}"
        yield f"{who}: {row['why']}" if row["why"] else \
            f"{who} -> {row['house']}{' (new here)' if row['new'] else ''}: {amounts(row)}"
    for title, name in (("Not found here", "unmatched"), ("Not carried in full", "kept"), ("Kept for later", "later")):
        if report[name]:
            yield f"{title}: {len(report[name])}"
            yield from (f"  {row['person']}: {row['name']}: {row['why']}" for row in report[name])
    yield from report["notes"]
