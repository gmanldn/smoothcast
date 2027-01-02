"""Find this house's file for something Plex knows about, or say why there is none.

Best evidence first: the end of the file's path, its exact size and length, a public id in its name,
then title and year or series, season and episode. Two equally good answers are no answer.
"""
from __future__ import annotations

import functools
import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

import media_names
from plex_library_db import EPISODE, MOVIE, TRACK, Item, Part

SAME_SECONDS = 1.5                              # two probes of one file
VERSION_SHARE = 0.02                            # another encoding of the same cut
CUT_SHARE = 0.25                                # another cut; beyond this it is something else
_SEASON_FOLDER = re.compile(r"(?i)(?:season|series|s)[ ._-]*\d{1,3}|specials?")
_LOCAL_ID = re.compile(r"(?i)[\[{(](imdb|tmdb|tvdb)(?:id)?[-=]([a-z0-9]+)[\]})]")
_PLAIN_WORDS = re.compile(r"\b(?:s\d+e\d+(?:e\d+)*|\d+x\d+|[se]\d+|ep|episode|season|series|specials?|movies?|films?|"
                          r"videos?|title|tracks?|parts?|cd|dvd|disc|disk|file|clip|audio)\b")


@dataclass(frozen=True)
class Place:
    """One local file and the stretch of the Plex item it covers."""
    key: str
    starts: float = 0.0
    length: float | None = None                 # what Plex measured
    local: float | None = None                  # what this house measured
    holds: frozenset[tuple[int | None, int | None]] = frozenset()


@dataclass(frozen=True)
class Match:
    places: tuple[Place, ...] = ()
    how: str = ""                               # path | size | id | title
    lost: str = ""                              # absent | unclear | different
    why: str = ""


@dataclass(frozen=True)
class _File:
    key: str
    tail: tuple[str, ...]
    size: int
    duration: float | None


@dataclass(frozen=True)
class _Named:
    """A file found by a title. ``weak`` titles come from its folder, and need the right length as well."""
    file: _File
    year: int | None = None
    weak: bool = False


def words(text: object) -> str:
    """Titles compared by their letters and digits: case, accents and punctuation do not count."""
    flat = unicodedata.normalize("NFKD", str(text or "").casefold())
    flat = re.sub("[\u0300-\u036f'\u2019`]", "", flat).replace("&", " and ")
    return " ".join(re.sub(r"[\W_]+", " ", flat).split())


@functools.lru_cache(maxsize=32_768)
def _title(text: str) -> tuple[str, int | None]:
    """(words, year) of a folder or title; the dot stands in for the extension media_names removes."""
    return words(media_names.clean_title(text + ".")) if text else "", media_names.parse_year(text + ".")


def tail(path: str) -> tuple[str, ...]:
    """Folder and file names of a Windows, network-share or Unix path, ready to compare."""
    pieces = path.split("/") if path.startswith("/") else re.split(r"[\\/]", path)
    return tuple(unicodedata.normalize("NFC", p).casefold() for p in pieces if p and not p.endswith(":"))


def _telling(pieces: tuple[str, ...]) -> bool:
    """Whether a name says which title it is: ``Season 01/S01E01.mkv`` could belong to any series."""
    names = [_title(p)[0] for p in pieces[:-1]] + [words(media_names.clean_title(pieces[-1]))]
    return any(sum(c.isalpha() for c in _PLAIN_WORDS.sub(" ", name)) >= 3 for name in names)


def _near(one: float | None, other: float | None, share: float = 0.0) -> bool | None:
    """None when either length is unknown."""
    return None if not one or not other else abs(one - other) <= max(SAME_SECONDS, share * max(one, other))


class House:
    """This house's files, indexed for each kind of evidence. ``rows`` are library index entries.

    ``twins`` are series titles Plex uses for more than one series, where only the year can decide.
    """

    def __init__(self, rows: Iterable[dict], twins: frozenset[str] = frozenset()) -> None:
        self._twins = twins
        self._tails: dict[tuple[str, ...], list[_File]] = defaultdict(list)
        self._sizes: dict[int, list[_File]] = defaultdict(list)
        self._titles: dict[tuple, dict[str, _Named]] = defaultdict(dict)
        self.count = 0
        for row in rows:
            file = _File(row["content_key"], tail("/" + row["rel_path"]), row["size"], row["duration"])
            self.count += 1
            for start in range(len(file.tail)):
                self._tails[file.tail[start:]].append(file)
            self._sizes[file.size].append(file)
            for key, year, weak in _local_keys(row):
                self._titles[key].setdefault(file.key, _Named(file, year, weak))

    def match(self, item: Item) -> Match:
        for how, find in (("path", self._by_path), ("size", self._by_size)):
            places = [place for version in item.versions for place in _version(version, find)]
            if places:
                return Match(tuple(places), how)
        return self._by_title(item)

    def _by_path(self, part: Part) -> _File | None:
        pieces = tail(part.path)
        shared = next((pieces[n:] for n in range(len(pieces)) if pieces[n:] in self._tails), None)
        if shared is None:
            return None
        files = self._tails[shared]
        exact = [f for f in files if f.size == part.size]
        if exact:
            return exact[0] if len(exact) == 1 else None
        likely = [f for f in files if _near(f.duration, part.duration) is not False]
        if len(likely) != 1 or not _telling(shared):
            return None
        all_of_it = len(shared) > 1 and shared == likely[0].tail
        return likely[0] if all_of_it or _near(likely[0].duration, part.duration) else None

    def _by_size(self, part: Part) -> _File | None:
        files = [f for f in self._sizes.get(part.size or -1, ()) if _near(f.duration, part.duration)]
        return files[0] if len(files) == 1 else None

    def _by_title(self, item: Item) -> Match:
        length = sum(p.duration or 0.0 for p in item.versions[0]) if item.versions else None
        holds = _holds(item)
        doubt = Match(lost="absent", why=_absent(item))
        for how, key, year in _plex_keys(item):
            sure, unsure = self._agreeing(how, key, year)
            files = sure or unsure
            near = [f for f in files if _near(f.duration, length, VERSION_SHARE)]
            if near and _one_title(near, item.kind, bool(sure)):
                return Match(tuple(Place(f.key, 0.0, length, f.duration, holds) for f in near), how)
            if len(sure) == 1 and _near(sure[0].duration, length, CUT_SHARE) is not False:
                return Match((Place(sure[0].key, 0.0, length, sure[0].duration, holds),), how)
            if files and doubt.lost == "absent":
                doubt = _doubt(files, length, bool(sure))
        return doubt

    def _agreeing(self, how: str, key: tuple, year: int | None) -> tuple[list[_File], list[_File]]:
        """Files with this title whose year agrees, and those that also need the right length."""
        sure: list[_File] = []
        unsure: list[_File] = []
        for named in self._titles.get(key, {}).values():
            known = named.year is not None and year is not None
            if known and abs((named.year or 0) - (year or 0)) > (1 if key[0] == "movie" else 0):
                continue
            if how == "id" or key[0] == "track":
                certain = True
            elif key[0] == "episode":
                if not known and key[1] in self._twins:
                    continue
                certain = not named.weak
            else:
                certain = known and named.year == year and not named.weak
            (sure if certain else unsure).append(named.file)
        return sure, unsure


def _version(version: list[Part], find: Callable[[Part], _File | None]) -> Iterator[Place]:
    starts = 0.0
    for part in version:
        file = find(part)
        if file is not None:
            yield Place(file.key, starts, part.duration, file.duration, part.holds)
        starts += part.duration or 0.0


def _holds(item: Item) -> frozenset[tuple[int | None, int | None]]:
    """The episodes that share this one's file in Plex, itself included; empty when it has a file to itself."""
    return item.versions[0][0].holds if item.versions else frozenset()


def _one_title(files: list[_File], kind: int, sure: bool) -> bool:
    """Several files may be one title in several qualities; for a series only if they sit together."""
    return len(files) == 1 or (sure and (kind == MOVIE or len({f.tail[:-1] for f in files}) == 1))


def _absent(item: Item) -> str:
    if item.gone:
        return "Plex no longer has it, and no file here has its name"
    return "no file here has its name, size or title" if item.versions else "Plex has no file for it"


def _doubt(files: list[_File], length: float | None, sure: bool) -> Match:
    if len(files) > 1:
        return Match(lost="unclear", why=f"{len(files)} files here fit equally well")
    if not sure:
        return Match(lost="unclear", why="a file here has this title, but its year or length does not confirm it")
    return Match(lost="different", why=f"a file here has this title but runs {(files[0].duration or 0) / 60:.0f} "
                                       f"minutes, not {(length or 0) / 60:.0f}")


# -- title keys ----------------------------------------------------------
def _local_keys(row: dict) -> Iterator[tuple[tuple, int | None, bool]]:
    """(key, year, weak) for every title this file could go by."""
    pieces = str(row["rel_path"]).split("/")
    if row["kind"] == "music":
        for artist in {words(row["artist"]), words(row["album_artist"])} - {""}:
            yield ("track", artist, words(row["album"]), words(row["title"])), None, False
        return
    ids = {f"{source.lower()}:{value.lower()}" for piece in pieces for source, value in _LOCAL_ID.findall(piece)}
    clean = [_LOCAL_ID.sub("", piece).strip() for piece in pieces]
    folder = clean[-2] if len(clean) > 1 else ""
    if row["season"] is not None and row["episode"] is not None:
        place = (row["season"], row["episode"])
        for public in ids:
            yield ("id", public, *place), None, False
        parsed = media_names.parse_episode(clean[-1])
        title, year = _title(parsed[0]) if parsed else ("", None)
        above = _title(next((c for c in reversed(clean[:-1]) if not _SEASON_FOLDER.fullmatch(c)), ""))
        if not title:                           # the file only says S01E02: the series is the folder above
            title, year = above
        elif title == above[0]:
            year = year or above[1]
        if title:
            yield ("episode", title, *place), year, False
        if above[0] and above[0] != title:      # ``The Wire/tw.s01e02.mkv``
            yield ("episode", above[0], *place), above[1], True
        return
    for public in ids:
        yield ("id", public), None, False
    for text, weak in ((clean[-1].rsplit(".", 1)[0], False), (folder, True)):
        title, year = _title(text)
        if title:
            yield ("movie", title), year, weak


def _plex_keys(item: Item) -> Iterator[tuple[str, tuple, int | None]]:
    if item.kind == EPISODE and item.season is not None and item.episode is not None:
        # This house knows a file with several episodes by its first one.
        number = min((e for s, e in _holds(item) if s == item.season and e is not None), default=item.episode)
        for public in sorted(item.ids):
            yield "id", ("id", public, item.season, number), None
        title, year = _title(item.show)
        if title:
            yield "title", ("episode", title, item.season, number), item.show_year or year
    elif item.kind == TRACK and item.show and item.title:
        yield "title", ("track", words(item.show), words(item.album), words(item.title)), None
    elif item.kind == MOVIE:
        for public in sorted(item.ids):
            yield "id", ("id", public), None
        for text in dict.fromkeys(filter(None, (item.title, item.original))):
            if item.year:
                yield "title", ("movie", words(text)), item.year
            title, year = _title(text)          # Plex never identified it: its title is the file's name
            if title and title != words(text) or not item.year:
                yield "title", ("movie", title), item.year or year


def twins(items: Iterable[Item], show_kind: int) -> frozenset[str]:
    """Series titles that Plex uses for more than one series."""
    guids: dict[str, set[str]] = defaultdict(set)
    for item in items:
        if item.kind == show_kind:
            guids[_title(item.title)[0]].add(item.guid)
    return frozenset(title for title, found in guids.items() if len(found) > 1)
