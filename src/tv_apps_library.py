"""The house library as a tree a TV app can browse: views, films, series, seasons, episodes, music.

Built from the library index (never from request paths) and rebuilt only when the index changes.
Item ids are 32 hex digits derived from the content key, so they survive a rename or a move.
Only folders the host shares are here: the same rule guests get in the room.
"""
from __future__ import annotations

import hashlib
import re
import threading
import time
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import media_names

TICKS = 10_000_000                              # Jellyfin counts time in 100 ns steps
VIEW_KINDS = frozenset(("CollectionFolder", "UserView"))      # the second holds one person's playlists
LISTS = frozenset(("Playlist", "BoxSet"))       # laid over the tree for each person by tv_apps_lists
FOLDERS = frozenset(("UserRootFolder", "Series", "Season", "MusicAlbum", "MusicArtist")) | VIEW_KINDS | LISTS
VIEWS = (("Movies", "movies"), ("Shows", "tvshows"), ("Music", "music"))
PAGE = 5000

_SEASON_DIR = re.compile(r"(?i)^(?:(?:season|series|staffel|saison|temporada|s)[ ._-]*(\d{1,4})\b.*|specials)$")
_EPISODE_END = re.compile(r"(?i)S\d{1,4}[ ._-]*E\d{1,4}(?:[ ._]*-[ ._]*|[ ._-]*E)(\d{1,4})(?!\d|p\b)")
_EXTRA_FILE = re.compile(r"(?i)[ ._-](trailer|sample|featurette|behindthescenes|deleted|deletedscene|interview|scene"
                         r"|clip|short|extra|other)$|^(trailer|sample)$")
_EXTRA_DIRS = frozenset(("trailers", "trailer", "extras", "extra", "samples", "sample", "featurettes", "shorts",
                         "behind the scenes", "deleted scenes", "interviews", "scenes", "clips", "other"))
_SORT_DROP = re.compile(r"[,&\-{}']")
_ARTICLE = re.compile(r"(?:^|(?<= ))(?:the|a|an) ")


@dataclass(frozen=True, slots=True)
class Item:
    id: str                                     # 32 lower-case hex digits
    kind: str                                   # Jellyfin type: Movie, Series, Season, Episode, ...
    name: str
    key: str = ""                               # content key of the file; "" for a folder-like item
    parent: str = ""                            # id of the season, series, album or view above
    row: dict | None = None                     # the index entry, for items that are one file
    sort: str = ""
    year: int | None = None
    index: int | None = None                    # episode, season or track number
    index_end: int | None = None                # last episode of a file that holds several
    group: int | None = None                    # season number of an episode, disc of a track
    added: float = 0.0                          # seconds since 1970; newest child for a folder
    ticks: int = 0
    series: str = ""                            # id
    season: str = ""                            # id
    album: str = ""                             # id
    genres: tuple[str, ...] = ()
    artists: tuple[str, ...] = ()
    album_artist: str = ""
    where: tuple[str, str] = ("", "")           # (library folder id, directory inside it)
    view: str = ""                              # id of the view it is under; "" for trailers and extras
    media: str = ""                             # what a playlist plays: Audio or Video
    covers: tuple[str, ...] = ()                # ids of films or albums whose picture a list may show

    @property
    def folder(self) -> bool:
        return self.kind in FOLDERS

    @property
    def saved_as(self) -> str:
        """What this item's watched state is stored under: the content key, so it survives a move
        and an import can write it; the id for a series or season, which has no file."""
        return self.key or self.id


def item_id(kind: str, key: str) -> str:
    return hashlib.sha256(f"tv-apps\0{kind}\0{key}".encode("utf-8", "surrogatepass")).hexdigest()[:32]


def file_id(key: str) -> str:
    """One id per file whatever it is filed as, so a film re-read as an episode keeps its links."""
    return item_id("file", key)


ROOT_ID = item_id("UserRootFolder", "")


def clean_id(value: object) -> str:
    return str(value or "").replace("-", "").lower()


def plain(text: str) -> str:
    """Lower case without accents: what searching and grouping compare."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def same(text: str) -> str:
    return "".join(c for c in plain(text) if c.isalnum())


def sort_name(name: str) -> str:
    """"The Matrix 2" -> "matrix 0000000002", the order the real server lists names in."""
    text = re.sub(r"[.+%]", " ", _SORT_DROP.sub("", name.lower()))
    text = "".join(c for c in text if c in "()[]_!?#:;/\\\"*@" or not unicodedata.category(c).startswith("P"))
    text = _ARTICLE.sub("", " ".join(text.split()) + " ").strip()
    return re.sub(r"\d+", lambda m: m[0].zfill(10), text) or name.lower()


def _genres(value: object) -> tuple[str, ...]:
    return tuple(dict.fromkeys(p.strip() for p in re.split(r"[;/,|]", str(value or "")) if p.strip()))


class Snapshot:
    """The whole tree at one moment. Never changed after it is built, so readers need no lock."""

    def __init__(self, rows: Iterable[dict] = (), label: Callable[[str], str] = lambda _id: "") -> None:
        self.label = label                      # folder id -> the name the host gave it
        self.items: dict[str, Item] = {}
        self.children: dict[str, tuple[Item, ...]] = {}
        self.extras: dict[str, tuple[Item, ...]] = {}
        self.plain: dict[str, str] = {}
        self.notes: dict[tuple[str, ...], Any] = {}      # answers worth keeping for as long as the tree stands
        self.titles: dict[tuple[str, str], set[tuple[str, int | None]]] = defaultdict(set)   # films by directory
        _Builder(self, label).build(list(rows))
        self.listed = tuple(sorted((i for i in self.items.values() if i.view or i.kind == "CollectionFolder"),
                                   key=lambda i: (i.sort, i.name, i.id)))
        self.plain.update((i.id, plain(i.name)) for i in self.listed)

    @property
    def views(self) -> tuple[Item, ...]:
        return self.children.get(ROOT_ID, ())

    def alone(self, item: Item) -> bool:
        """Whether a film has its directory to itself (two versions of one film still do)."""
        return len(self.titles.get(item.where, ())) == 1

    def below(self, item: Item) -> Iterator[Item]:
        """Everything under *item*, depth first."""
        for child in self.children.get(item.id, ()):
            yield child
            if child.folder:
                yield from self.below(child)

    def files(self, item: Item) -> Iterator[Item]:
        """The playable files *item* stands for: itself, or everything under a folder."""
        return (i for i in self.below(item) if i.key) if item.folder else iter((item,))


@dataclass
class _Show:
    names: Counter = field(default_factory=Counter)
    year: int | None = None
    where: tuple[str, str] = ("", "")
    episodes: list[Item] = field(default_factory=list)


class _Builder:
    def __init__(self, tree: Snapshot, label: Callable[[str], str]) -> None:
        self.tree, self.label = tree, label
        self.view = {kind: item_id("CollectionFolder", kind) for _name, kind in VIEWS}

    def build(self, rows: list[dict]) -> None:
        films: list[dict] = []
        extras: list[dict] = []
        tracks: list[dict] = []
        shows: dict[str, _Show] = defaultdict(_Show)
        for row in rows:
            if row["kind"] == "music":
                tracks.append(row)
            elif not self._episode(row, shows):
                (extras if _extra(row) else films).append(row)
        top = {"movies": self._films(films, extras), "tvshows": self._shows(shows), "music": self._music(tracks)}
        views = []
        for name, kind in VIEWS:
            if top[kind]:
                view = Item(self.view[kind], "CollectionFolder", name, parent=ROOT_ID, sort=name.lower())
                views.append(self._folder(view, top[kind]))
        root = Item(ROOT_ID, "UserRootFolder", "Media Folders", sort="media folders")
        self._folder(root, views, order=views.index)

    def _folder(self, item: Item, children: list[Item], *, order: Callable[[Item], Any] | None = None) -> Item:
        ordered = tuple(sorted(children, key=order or (lambda i: (i.sort, i.name, i.id))))
        made = replace(item, added=max((c.added for c in ordered), default=0.0))
        self.tree.items[made.id] = made
        self.tree.children[made.id] = ordered
        return made

    def _file(self, kind: str, row: dict, name: str, **more: Any) -> Item:
        made = Item(file_id(row["content_key"]), kind, name, row["content_key"], row=row,
                    added=row["mtime_ns"] / 1e9, ticks=round((row["duration"] or 0) * TICKS),
                    genres=_genres(row["genre"]), where=(row["folder_id"], _parts(row)[0]),
                    **{"sort": sort_name(name), **more})
        self.tree.items[made.id] = made
        return made

    # -- films -----------------------------------------------------------
    def _films(self, films: list[dict], extras: list[dict]) -> list[Item]:
        view = self.view["movies"]
        crowd = Counter((row["folder_id"], _parts(row)[0]) for row in films)
        made: list[Item] = []
        home: dict = {}
        for row in films:
            place = (row["folder_id"], _parts(row)[0])
            name, year = _film_name(row, alone=crowd[place] == 1)
            film = self._file("Movie", row, name, parent=view, view=view, year=year)
            made.append(film)
            self.tree.titles[place].add((name, year))
            home.setdefault(place, film)
        owned: dict[str, list[Item]] = defaultdict(list)
        for row in extras:
            folder, stem = _parts(row)
            owner = home.get((row["folder_id"], folder)) or home.get((row["folder_id"], folder.rpartition("/")[0]))
            title = media_names.clean_title(row["rel_path"].rpartition("/")[2])
            if owner is None:                    # nothing it belongs to: an ordinary film after all
                made.append(self._file("Movie", row, title, parent=view, view=view, year=media_names.parse_year(stem)))
                continue
            trailer = "trailer" in f"{folder.rpartition('/')[2]}/{stem}".lower()
            owned[owner.id].append(self._file("Trailer" if trailer else "Video", row, title, parent=owner.id))
        self.tree.extras = {key: tuple(value) for key, value in owned.items()}
        return made

    # -- series ----------------------------------------------------------
    def _episode(self, row: dict, shows: dict[str, _Show]) -> bool:
        folder, stem = _parts(row)
        names = folder.split("/") if folder else []
        in_season = _SEASON_DIR.match(names[-1]) if names else None
        above = names[-2] if len(names) > 1 else self.label(row["folder_id"])
        number, index = row["season"], row["episode"]
        if number is None:
            if in_season is None or len(names) < 2 or _extra(row):
                return False                     # a film; "Season 1" alone at the top says no series name
            number = int(in_season[1] or 0)
        told = row["show"] or ""                 # from the file name; the folder's name when it said nothing
        if in_season and same(told) == same(names[-1]):
            told = ""
        parent = names[-1] if names else ""
        if in_season and (len(names) > 1 or not told or same(above) == same(told)):
            title, where = above, folder.rpartition("/")[0]
        elif parent and not in_season and (not told or same(media_names.clean_title(parent + ".x")) == same(told)):
            title, where = parent, folder
        else:
            title, where = told, folder
        year = media_names.parse_year(title)
        name = _title(title) or title or "Unknown"
        show = shows[f"{same(name) or name}\0{year or ''}"]
        show.names[name] += 1 if name == told else 1000   # a folder's spelling beats a file's
        show.year = year
        show.where = show.where if show.where[0] else (row["folder_id"], where)
        end = _EPISODE_END.search(stem)
        last = int(end[1]) if end and index and index < int(end[1]) < index + 50 else None
        name = _episode_name(stem)
        show.episodes.append(self._file("Episode", row, name, index=index, index_end=last, group=number,
                                        year=row["year"], sort=f"{number:03d} - {index or 0:04d} - {name}",
                                        view=self.view["tvshows"]))
        return True

    def _shows(self, shows: dict[str, _Show]) -> list[Item]:
        view, made = self.view["tvshows"], []
        for key, show in shows.items():
            series = item_id("Series", key)
            name = max(show.names, key=lambda n: (show.names[n], n != n.lower(), n))
            numbered: dict[int, list[Item]] = defaultdict(list)
            for episode in show.episodes:
                numbered[episode.group or 0].append(episode)
            seasons = []
            for number, episodes in numbered.items():
                season = item_id("Season", f"{key}\0{number}")
                placed = [replace(e, parent=season, series=series, season=season) for e in episodes]
                self.tree.items.update((e.id, e) for e in placed)
                seasons.append(self._folder(
                    Item(season, "Season", f"Season {number}" if number else "Specials", parent=series, index=number,
                         series=series, sort=f"{number:04d}", where=placed[0].where, view=view),
                    placed, order=lambda e: (e.index is None, e.index or 0, e.sort, e.id)))
            genres = tuple(dict.fromkeys(g for e in show.episodes for g in e.genres))
            made.append(self._folder(Item(series, "Series", name, parent=view, year=show.year, sort=sort_name(name),
                                          genres=genres, where=show.where, view=view),
                                     seasons, order=lambda s: s.index))
        return made

    # -- music -----------------------------------------------------------
    def _music(self, rows: list[dict]) -> list[Item]:
        view = self.view["music"]
        albums: dict[tuple[str, str], list[dict]] = defaultdict(list)
        loose = []
        for row in rows:
            if row["album"]:
                albums[same(row["album_artist"] or "") or _parts(row)[0], same(row["album"])].append(row)
            else:
                loose.append(self._track(row, parent=view, view=view))
        artists: dict[str, tuple[str, list[Item]]] = {}
        for key, tracks in albums.items():
            singers = tuple(sorted({t["artist"] for t in tracks if t["artist"]}, key=plain))
            by = tracks[0]["album_artist"] or (singers[0] if len(singers) == 1 else "Various Artists")
            album, name = item_id("MusicAlbum", "\0".join(key)), tracks[0]["album"]
            artist = item_id("MusicArtist", same(by))
            made = [self._track(t, parent=album, album=album, album_artist=by, view=view) for t in tracks]
            done = self._folder(
                Item(album, "MusicAlbum", name, parent=artist, sort=sort_name(name), album_artist=by, artists=singers,
                     year=next((t["year"] for t in tracks if t["year"]), None), ticks=sum(t.ticks for t in made),
                     genres=tuple(dict.fromkeys(g for t in made for g in t.genres)), where=made[0].where, view=view),
                made, order=lambda t: (t.group or 0, t.index or 0, t.sort, t.id))
            artists.setdefault(artist, (by, []))[1].append(done)
        for row in rows:                         # a guest on a track has a page too, though no shelf of their own
            guest = item_id("MusicArtist", same(row["artist"] or ""))
            if row["artist"] and guest not in artists:
                self.tree.items[guest] = Item(guest, "MusicArtist", row["artist"], parent=view,
                                              sort=sort_name(row["artist"]))
        return loose + [
            self._folder(Item(key, "MusicArtist", name, parent=view, sort=sort_name(name), view=view,
                              genres=tuple(dict.fromkeys(g for a in owned for g in a.genres)),
                              where=(owned[0].where[0], owned[0].where[1].rpartition("/")[0])), owned)
            for key, (name, owned) in artists.items()]

    def _track(self, row: dict, **more: Any) -> Item:
        name = row["title"]
        return self._file("Audio", row, name, year=row["year"], index=row["track"], group=row["disc"],
                          artists=(row["artist"],) if row["artist"] else (),
                          sort=(f"{row['track']:04d} - " if row["track"] else "") + name, **more)


def _parts(row: dict) -> tuple[str, str]:
    """(directory, file name without its extension) of an index entry."""
    folder, _, name = row["rel_path"].rpartition("/")
    return folder, name.rpartition(".")[0] or name


def _extra(row: dict) -> bool:
    folder, stem = _parts(row)
    return bool(_EXTRA_FILE.search(stem)) or ("/" in folder and folder.rpartition("/")[2].lower() in _EXTRA_DIRS)


def _title(text: str) -> str:
    """What comes before the release year, whole ("Colour Bars HEVC (2020)" is a name); else less its tags."""
    spaced = re.sub(r"[._]+", " ", text)
    years = list(media_names._YEAR.finditer(spaced))
    head = " ".join(spaced[:years[-1].start()].split()).rstrip(" -([") if years else ""
    return head or media_names.clean_title(text + ".x").removesuffix(".x")


def _film_name(row: dict, *, alone: bool) -> tuple[str, int | None]:
    """Name and year from the film's own folder or its file. A title tag is too often junk to trust."""
    folder, stem = _parts(row)
    own = folder.rpartition("/")[2]
    name, year = _title(stem) or stem, media_names.parse_year(stem)
    if alone and own:
        named, dated = _title(own) or own, media_names.parse_year(own)
        if dated or same(named) == same(name):
            name, year = named, dated or year
    if name == str(year):
        return name, None                        # "1984.mkv" is a title
    return name, year or row["year"]


def _episode_name(stem: str) -> str:
    """The file's own words, as the real server shows them, without trailing quality tags."""
    return media_names._JUNK.sub("", stem).strip(" .-_[(") or stem


EMPTY = Snapshot()


class Library:
    def __init__(self, indexer: Callable[[], Any], *, clock: Callable[[], float] = time.monotonic) -> None:
        """``indexer()`` is the live ``LibraryIndexer`` or None while the house has no folders."""
        self._indexer, self._clock = indexer, clock
        self._lock = threading.Lock()
        self._tree, self._mark, self._shared = EMPTY, (), ()   # type: tuple[Any, Any, Any]
        self._cost, self._built = 0.0, 0.0

    def snapshot(self) -> Snapshot:
        """The current tree. A first scan changes the index with every file, so rebuilding is held to a
        tenth of the time; a change in what the host shares is never held back."""
        indexer = self._indexer()
        if indexer is None:
            return EMPTY
        with self._lock:
            shared = (id(indexer), tuple(map(str, indexer.shared_roots())))
            mark = indexer.generation()
            started = self._clock()
            if shared == self._shared and (mark == self._mark or started - self._built < 10 * self._cost):
                return self._tree
            rows: list[dict] = []
            cursor: str | None = None
            while True:
                page, cursor, _ = indexer.snapshot_page(cursor, PAGE, shared_only=True)
                rows += page
                if cursor is None:
                    break
            self._tree, self._mark, self._shared = Snapshot(rows, indexer.folder_label), mark, shared
            self._built = self._clock()
            self._cost = self._built - started
            return self._tree

    def items(self) -> tuple[Item, ...]:
        return self.snapshot().listed

    def children(self, item: Item | None = None) -> tuple[Item, ...]:
        """What is directly under *item*; the views when it is None."""
        return self.snapshot().children.get(item.id if item else ROOT_ID, ())

    def item(self, value: object) -> Item | None:
        return self.snapshot().items.get(clean_id(value))

    def path(self, item: Item) -> Path | None:
        """The file to serve, re-checked against the index on every call; None when it is gone."""
        indexer = self._indexer()
        return indexer.resolve_path(item.key) if indexer is not None and item.key else None

    def facts(self, item: Item) -> dict:
        """Probe facts (container, duration, streams) for a file item; {} when unknown."""
        indexer = self._indexer()
        if indexer is None or not item.key:
            return {}
        row = item.row or {}
        return {**indexer.technical_facts(item.key),
                **{name: row[name] for name in ("duration", "width", "height") if row.get(name) is not None}}
