"""Read a copy of a Plex library database without ever changing it.

The table and column facts here were read from a database made by Plex Media Server 1.43.6 itself.
Stock SQLite cannot use Plex's own collation (``icu_root``) or tokenizer (``collating``), so nothing
here sorts by ``title_sort``, touches the search tables, or asks SQLite to check the whole file.
"""
from __future__ import annotations

import contextlib
import datetime
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import urllib.parse
import zipfile
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import sqlite_busy

DB_NAME = "com.plexapp.plugins.library.db"
_WANTED = re.compile(re.escape(DB_NAME) + r"(-\d{4}-\d{2}-\d{2})?", re.I)     # the file, or a dated backup
_INSIDE = ("", "Databases", "Plug-in Support/Databases", "Plex Media Server/Plug-in Support/Databases",
           "Library/Application Support/Plex Media Server/Plug-in Support/Databases")
SIDECARS = ("-wal", "-journal")                 # changes SQLite has not folded into the main file yet
MAX_ROWS = 3_000_000
MAX_BYTES = 32 * 1024 ** 3
MAX_MEMBERS = 200_000

MOVIE, SHOW, SEASON, EPISODE, ARTIST, ALBUM, TRACK, PLAYLIST, COLLECTION = 1, 2, 3, 4, 8, 9, 10, 15, 18
KINDS = {MOVIE: "Movie", SHOW: "Series", SEASON: "Season", EPISODE: "Episode", ARTIST: "MusicArtist",
         ALBUM: "MusicAlbum", TRACK: "Audio", PLAYLIST: "Playlist", COLLECTION: "BoxSet"}
GROUPS = (SHOW, SEASON, ARTIST, ALBUM)          # made of other items; own no file


class PlexLibraryError(Exception):
    """Something the person can act on: a wrong, damaged or busy file, or a move that cannot be done."""


@dataclass(frozen=True)
class Part:
    path: str
    size: int | None
    duration: float | None                      # seconds
    holds: frozenset[tuple[int | None, int | None]] = frozenset()   # (season, episode) sharing this file


@dataclass
class Item:
    id: int
    guid: str
    kind: int
    title: str = ""
    section: int | None = None                  # the Plex library it is in
    original: str = ""
    year: int | None = None
    show: str = ""                              # the series, or the artist of a track
    show_year: int | None = None
    album: str = ""
    season: int | None = None
    episode: int | None = None
    ids: frozenset[str] = frozenset()           # "imdb:tt0111161"; an episode carries its series' ids
    versions: list[list[Part]] = field(default_factory=list)
    children: list[int] = field(default_factory=list)
    gone: bool = False                          # only its viewing history is left in Plex

    @property
    def name(self) -> str:
        if self.kind in (EPISODE, SEASON):
            number = f"S{self.season or 0:02d}" + (f"E{self.episode or 0:02d}" if self.kind == EPISODE else "")
            return " ".join(filter(None, (self.show, number, self.title)))
        if self.kind in (TRACK, ALBUM):
            return " - ".join(filter(None, (self.show, self.title))) or self.guid
        year = f" ({self.year})" if self.year and str(self.year) not in self.title else ""
        return (self.title or self.guid) + year


@dataclass(frozen=True)
class Seen:
    """What one Plex account has done with one item."""
    account: int
    guid: str
    count: int = 0
    position: float = 0.0                       # seconds
    rating: float | None = None                 # out of 10
    last: float | None = None


@dataclass
class ItemList:
    """A playlist, which belongs to one account, or a collection, which belongs to the house."""
    guid: str
    name: str
    kind: int
    account: int | None = None
    smart: bool = False                         # a rule Plex evaluates, not a list
    members: list[int] = field(default_factory=list)    # item ids in order


@dataclass
class PlexLibrary:
    file: str
    accounts: dict[int, str] = field(default_factory=dict)
    items: dict[int, Item] = field(default_factory=dict)
    by_guid: dict[str, list[Item]] = field(default_factory=dict)
    seen: list[Seen] = field(default_factory=list)
    lists: list[ItemList] = field(default_factory=list)


def read(source: Path, scratch: Path | None = None) -> PlexLibrary:
    """Everything worth moving, from a database file, a zip, or a folder that holds one.

    ``scratch`` is where a temporary copy goes when one is needed, instead of the system's own place."""
    with _opened(Path(source), scratch) as (db, name):
        library = PlexLibrary(name)
        try:
            _read_all(db, library)
        except (sqlite3.DatabaseError, OverflowError) as exc:
            raise PlexLibraryError(f"{name} is damaged and cannot be read to the end ({exc}). Use one of the "
                                   "dated copies Plex keeps beside it.") from exc
    return library


# -- finding and opening the file ----------------------------------------
@contextlib.contextmanager
def _opened(source: Path, room: Path | None) -> Iterator[tuple[sqlite3.Connection, str]]:
    try:
        with tempfile.TemporaryDirectory(prefix="sc-plex-", dir=room) as scratch:
            original = path = _locate(source, Path(scratch))
            before = _signature(original)
            pending = [end for end in SIDECARS if (before[end] or (0, 0))[0]]
            if pending:                         # fold them in on a private copy; the original stays as it is
                path = _private_copy(original, pending, Path(scratch))
            _check_header(path, whole=not pending)
            how = "mode=rw" if pending else "mode=ro&immutable=1"
            db = sqlite_busy.connect_bounded(f"{path.resolve().as_uri()}?{how}", "background", uri=True)
            db.text_factory = lambda raw: raw.decode("utf-8", "replace")
            try:
                yield db, path.name
            finally:
                db.close()
            if original.parent != Path(scratch) and _signature(original) != before:
                raise PlexLibraryError("Plex changed this file while it was being read. Stop Plex, or use one of "
                                       "the dated copies beside it.")
    except (OSError, sqlite3.OperationalError) as exc:
        reason = getattr(exc, "strerror", None) or exc
        raise PlexLibraryError(f"The Plex database could not be opened: {reason}") from exc


def _signature(path: Path) -> dict[str, tuple[int, int] | None]:
    found: dict[str, tuple[int, int] | None] = {}
    for end in ("", *SIDECARS):
        try:
            info = os.stat(f"{path}{end}")
            found[end] = (info.st_size, info.st_mtime_ns)
        except FileNotFoundError:
            found[end] = None
    return found


def _best(names: list[str]) -> str:
    """The live file when there is one, otherwise the newest dated backup."""
    return min((n for n in names if n.lower() == DB_NAME), default="") or max(names)


def _locate(source: Path, scratch: Path) -> Path:
    if source.is_dir():
        for inside in _INSIDE:
            folder = source / inside
            if folder.is_dir():
                names = [n for n in os.listdir(folder) if _WANTED.fullmatch(n)]
                if names:
                    return folder / _best(names)
        raise PlexLibraryError(f"There is no {DB_NAME} in that folder. Plex keeps it in its data folder under "
                               "Plug-in Support, Databases.")
    if not source.exists():
        raise PlexLibraryError(f"There is no file called {source.name}")
    if not stat.S_ISREG(source.stat().st_mode):
        raise PlexLibraryError(f"{source.name} is not an ordinary file")
    if zipfile.is_zipfile(source):
        return _unzip(source, scratch)
    if source.name.endswith(("-wal", "-shm", "-journal")):
        raise PlexLibraryError(f"{source.name} belongs beside the database. Choose {DB_NAME} and keep this file "
                               "next to it.")
    return source


def _unzip(source: Path, scratch: Path) -> Path:
    """Only the database and its sidecars, under names of our own choosing."""
    try:
        with zipfile.ZipFile(source) as archive:
            members = {m.filename: m for m in archive.infolist()[:MAX_MEMBERS] if not m.is_dir()}
            names: dict[str, str] = {}
            for full in members:
                base = PurePosixPath(full.replace("\\", "/")).name
                if _WANTED.fullmatch(base):
                    names.setdefault(base, full)
            if not names:
                raise PlexLibraryError(f"There is no {DB_NAME} in that zip")
            chosen = _best(list(names))
            wanted = [(end, members[names[chosen] + end]) for end in ("", *SIDECARS)
                      if names[chosen] + end in members]
            _room_for(sum(m.file_size for _end, m in wanted), scratch)
            for end, member in wanted:
                with archive.open(member) as packed, open(scratch / (chosen + end), "xb") as out:
                    shutil.copyfileobj(packed, out, 1024 * 1024)
            return scratch / chosen
    except (zipfile.BadZipFile, EOFError, NotImplementedError) as exc:
        raise PlexLibraryError(f"That zip is damaged or uses a format that cannot be read ({exc})") from exc
    except RuntimeError as exc:                 # how zipfile reports a password
        raise PlexLibraryError("That zip has a password. Unzip it first.") from exc


def _room_for(size: int, folder: Path) -> None:
    if size > MAX_BYTES:
        raise PlexLibraryError("That database is too large to be a Plex library")
    if shutil.disk_usage(folder).free < size * 1.1 + 64 * 1024 ** 2:
        raise PlexLibraryError(f"Reading this needs {size // 1024 ** 2 + 64} MB of free space for a temporary copy")


def _private_copy(path: Path, pending: list[str], scratch: Path) -> Path:
    if path.parent == scratch:                  # already ours: it came out of a zip
        return path
    before = _signature(path)
    _room_for(sum(info[0] for info in before.values() if info), scratch)
    target = scratch / path.name
    for end in ("", *pending):
        shutil.copyfile(f"{path}{end}", f"{target}{end}")
    if _signature(path) != before:
        raise PlexLibraryError("Plex is using this file. Stop Plex, or use one of the dated copies beside it.")
    return target


def _check_header(path: Path, *, whole: bool) -> None:
    size = path.stat().st_size
    with open(path, "rb") as handle:
        head = handle.read(100)
    if not size:
        raise PlexLibraryError(f"{path.name} is empty")
    if not head.startswith(b"SQLite format 3\0"):
        raise PlexLibraryError(f"{path.name} is not a database that can be read: it is encrypted, damaged, or "
                               f"another kind of file. Choose {DB_NAME}.")
    page = int.from_bytes(head[16:18], "big") if len(head) == 100 else 0
    page = 65536 if page == 1 else page
    if not page or (whole and size < page * int.from_bytes(head[28:32], "big")):
        raise PlexLibraryError(f"{path.name} is cut short, probably by an unfinished copy. Copy it again.")


# -- reading -------------------------------------------------------------
def _columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}


def _rows(db: sqlite3.Connection, table: str, wanted: tuple[str, ...], rest: str = "") -> Iterator[tuple]:
    """The named columns, with NULL for any that this version of Plex does not have."""
    have = _columns(db, table)
    if not have:
        return
    fields = ", ".join(f'"{name}"' if name in have else "NULL" for name in wanted)
    for count, row in enumerate(db.execute(f'SELECT {fields} FROM "{table}" {rest}')):
        if count >= MAX_ROWS:
            raise PlexLibraryError(f"This library has more than {MAX_ROWS:,} rows of {table}, which is too many")
        yield row


def _require_plex(db: sqlite3.Connection, name: str) -> None:
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    needed = {"accounts", "metadata_items", "metadata_item_settings", "media_items", "media_parts"}
    if needed <= tables:
        return
    if tables == {"blobs"} or "blobs" in name:
        raise PlexLibraryError(f"{name} holds Plex's pictures, not what people watched. Choose {DB_NAME}.")
    raise PlexLibraryError(f"{name} is a database, but not a Plex library. Choose {DB_NAME}.")


def _whole(value: object) -> int | None:
    return int(value) if isinstance(value, (int, float)) and abs(value) < 2 ** 62 else None


def _seconds(milliseconds: object) -> float | None:
    number = _whole(milliseconds)
    return number / 1000 if number and number > 0 else None


def when(value: object) -> float | None:
    """A Plex time: seconds since 1970, or the ``2016-04-01 20:15:00`` text older versions wrote."""
    if isinstance(value, str):
        try:
            return datetime.datetime.fromisoformat(value.strip()[:19]).replace(
                tzinfo=datetime.timezone.utc).timestamp()
        except ValueError:
            return None
    return float(value) if isinstance(value, (int, float)) and 0 < value < 1e11 else None


def _released(value: object) -> int | None:
    if isinstance(value, str):
        return int(value[:4]) if value[:4].isdigit() else None
    if isinstance(value, (int, float)) and abs(value) < 1e11:       # before 1970 is negative
        return (datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=float(value))).year
    return None


_AGENT_ID = re.compile(r"(?:com\.plexapp\.agents\.)?(imdb|themoviedb|thetvdb|tmdb|tvdb)://([a-z0-9]+)", re.I)
_SOURCES = {"themoviedb": "tmdb", "thetvdb": "tvdb"}


def _public_id(text: str) -> str:
    found = _AGENT_ID.match(text)
    if not found:
        return ""
    source = found[1].lower()
    return f"{_SOURCES.get(source, source)}:{found[2].lower()}"


def _read_all(db: sqlite3.Connection, library: PlexLibrary) -> None:
    _require_plex(db, library.file)
    for number, name in _rows(db, "accounts", ("id", "name")):
        library.accounts[number] = " ".join(str(name or "").split())
    parents = _read_items(db, library)
    _read_ids(db, library)
    _link(library, parents)
    _read_parts(db, library)
    _read_seen(db, library)
    _read_gone(db, library)
    _read_playlists(db, library)
    _read_collections(db, library)


def _read_items(db: sqlite3.Connection, library: PlexLibrary) -> dict[int, int]:
    parents: dict[int, int] = {}
    wanted = ("id", "guid", "metadata_type", "title", "original_title", "year", "originally_available_at",
              "index", "parent_id", "library_section_id")
    for number, guid, kind, title, original, year, released, index, parent, section in _rows(
            db, "metadata_items", wanted):
        item = Item(number, str(guid or ""), _whole(kind) or 0, str(title or ""), section, str(original or ""),
                    _whole(year) or _released(released))
        if item.kind == SEASON:
            item.season = _whole(index)
        elif item.kind in (EPISODE, TRACK):
            item.episode = _whole(index)
        library.items[number] = item
        if parent:
            parents[number] = parent
        if item.guid:
            library.by_guid.setdefault(item.guid, []).append(item)
    return parents


def _read_ids(db: sqlite3.Connection, library: PlexLibrary) -> None:
    """Public ids: inside the guid for older agents, tags such as ``imdb://tt0111161`` for newer ones."""
    for item in library.items.values():
        public = _public_id(item.guid)
        if public:
            item.ids = frozenset((public,))
    tags = {number: _public_id(tag) for number, tag in _rows(db, "tags", ("id", "tag"), "WHERE tag LIKE '%://%'")
            if isinstance(tag, str) and _public_id(tag)}
    if not tags or not _columns(db, "taggings"):
        return
    for owner, tag in _rows(db, "taggings", ("metadata_item_id", "tag_id"),
                            "WHERE tag_id IN (SELECT id FROM tags WHERE tag LIKE '%://%')"):
        if tag in tags and owner in library.items:
            library.items[owner].ids |= {tags[tag]}


def _link(library: PlexLibrary, parents: dict[int, int]) -> None:
    """Give seasons, episodes, albums and tracks what they inherit from the items above them."""
    items = library.items
    for number, parent in parents.items():
        if parent in items:
            items[parent].children.append(number)
    for show in [i for i in items.values() if i.kind in (SHOW, ARTIST)]:
        for middle in (items[n] for n in show.children):
            middle.show, middle.show_year = show.title, show.year
            for leaf in (items[n] for n in middle.children):
                leaf.show, leaf.show_year, leaf.season = show.title, show.year, middle.season
                leaf.album = middle.title if show.kind == ARTIST else ""
                leaf.ids = show.ids or leaf.ids


def _read_parts(db: sqlite3.Connection, library: PlexLibrary) -> None:
    owners: dict[int, tuple[int, float | None, bool]] = {}
    for number, item, duration, deleted in _rows(db, "media_items", ("id", "metadata_item_id", "duration",
                                                                    "deleted_at")):
        if item in library.items:
            owners[number] = (item, _seconds(duration), bool(deleted))
    found: dict[int, list[tuple]] = defaultdict(list)
    sharing: dict[str, set[tuple[int | None, int | None]]] = defaultdict(set)
    for media, path, size, duration, deleted in _rows(
            db, "media_parts", ("media_item_id", "file", "size", "duration", "deleted_at"),
            'ORDER BY media_item_id, "index", id'):
        if media in owners and isinstance(path, str) and path:
            found[media].append((path, _whole(size) or None, _seconds(duration), bool(deleted)))
            item = library.items[owners[media][0]]
            if item.kind == EPISODE:
                sharing[path].add((item.season, item.episode))
    trashed: dict[int, list[list[Part]]] = defaultdict(list)
    for media, parts in found.items():
        number, whole, deleted = owners[media]
        version = [Part(path, size, duration or (whole if len(parts) == 1 else None),
                        frozenset(sharing[path]) if len(sharing.get(path, ())) > 1 else frozenset())
                   for path, size, duration, _gone in parts]
        gone = deleted or any(part[3] for part in parts)
        (trashed[number] if gone else library.items[number].versions).append(version)
    for number, versions in trashed.items():    # Plex lost sight of the file; it may be the one that moved here
        if not library.items[number].versions:
            library.items[number].versions = versions


def _read_seen(db: sqlite3.Connection, library: PlexLibrary) -> None:
    merged: dict[tuple[int, str], Seen] = {}
    wanted = ("account_id", "guid", "view_count", "view_offset", "rating", "last_viewed_at")
    for account, guid, count, offset, rating, last in _rows(db, "metadata_item_settings", wanted):
        if not guid or account is None:
            continue
        score = float(rating) if isinstance(rating, (int, float)) and 0 < rating <= 10 else None
        one = Seen(account, str(guid), max(0, _whole(count) or 0), _seconds(offset) or 0.0, score, when(last))
        other = merged.get((account, one.guid))
        if other:                               # Plex means one row each; keep the newer place, lose nothing else
            new, old = (one, other) if (one.last or 0) >= (other.last or 0) else (other, one)
            one = Seen(account, one.guid, max(new.count, old.count), new.position,
                       new.rating if new.rating is not None else old.rating, new.last or old.last)
        merged[account, one.guid] = one
    library.seen = [s for s in merged.values() if s.count or s.position or s.rating is not None]


def _read_gone(db: sqlite3.Connection, library: PlexLibrary) -> None:
    """Name what was watched and later removed from Plex; its file may well be in this house."""
    missing = {s.guid for s in library.seen} - library.by_guid.keys()
    wanted = ("guid", "metadata_type", "grandparent_title", "parent_title", "parent_index", "index", "title",
              "originally_available_at")
    for guid, kind, show, album, season, episode, title, released in _rows(db, "metadata_item_views", wanted):
        if guid in missing and guid not in library.by_guid:
            item = Item(0, guid, _whole(kind) or 0, str(title or ""), year=_released(released), gone=True)
            public = _public_id(guid)
            if public:
                item.ids = frozenset((public,))
            if item.kind in (EPISODE, TRACK):
                item.show, item.season, item.episode = str(show or ""), _whole(season), _whole(episode)
                item.album, item.year = str(album or "") if item.kind == TRACK else "", None
            library.by_guid[guid] = [item]


def _extra(text: object) -> dict[str, str]:
    """Plex's ``extra_data``: JSON in newer versions, a query string in older ones."""
    if not isinstance(text, str) or not text:
        return {}
    if text.startswith("{"):
        try:
            found = json.loads(text)
        except (ValueError, RecursionError):
            return {}
        return {str(key): str(value) for key, value in found.items()} if isinstance(found, dict) else {}
    return dict(urllib.parse.parse_qsl(text))


def _extras(db: sqlite3.Connection, kind: int) -> dict[int, dict[str, str]]:
    return {number: _extra(text) for number, text in
            _rows(db, "metadata_items", ("id", "extra_data"), f"WHERE metadata_type = {kind:d}")}


def _read_playlists(db: sqlite3.Connection, library: PlexLibrary) -> None:
    owners: dict[int, list[int]] = defaultdict(list)
    for account, number in _rows(db, "metadata_item_accounts", ("account_id", "metadata_item_id"), "ORDER BY id"):
        owners[number].append(account)
    members: dict[int, list[int]] = defaultdict(list)
    rules: set[int] = set()
    for number, member, uri in _rows(db, "play_queue_generators", ("playlist_id", "metadata_item_id", "uri"),
                                     'ORDER BY playlist_id, "order", id'):
        members[number].append(member or 0)
        if uri and not member:
            rules.add(number)
    for number, extra in _extras(db, PLAYLIST).items():
        item, listed = library.items[number], members[number]
        owner = extra.get("pv:owner", "")
        accounts: list[int | None] = [*owners[number]] or [int(owner) if owner.isdigit() else None]
        library.lists += [ItemList(item.guid, item.title, PLAYLIST, account, number in rules and not any(listed), listed)
                          for account in dict.fromkeys(accounts)]


def _read_collections(db: sqlite3.Connection, library: PlexLibrary) -> None:
    """Members carry a tag that names the collection's guid; older versions only share its title."""
    tags: dict[str, list[int]] = defaultdict(list)
    for number, tag, extra in _rows(db, "tags", ("id", "tag", "extra_data"), "WHERE tag_type = 2"):
        tags[_extra(extra).get("at:guid") or "title:" + str(tag or "").casefold()].append(number)
    tagged: dict[int, list[int]] = defaultdict(list)
    if tags:
        for owner, tag in _rows(db, "taggings", ("metadata_item_id", "tag_id"),
                                'WHERE tag_id IN (SELECT id FROM tags WHERE tag_type = 2) ORDER BY "index", id'):
            tagged[tag].append(owner)
    for number, extra in _extras(db, COLLECTION).items():
        item = library.items[number]
        found = tags.get(item.guid) or tags.get("title:" + item.title.casefold(), [])
        members = [m for tag in found for m in tagged[tag]
                   if m in library.items and library.items[m].section == item.section]
        library.lists.append(ItemList(item.guid, item.title, COLLECTION, None, extra.get("at:smart") == "1",
                                      list(dict.fromkeys(members))))
