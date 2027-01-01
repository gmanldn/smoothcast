"""TV app routes: finding things. Lists, filters, search, what to watch next, and watched marks."""
from __future__ import annotations

import datetime
import random
import re
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from functools import partial
from typing import Any

import tv_apps_dto as dto
import tv_apps_images
import tv_apps_lists
from tv_apps_http import HttpError, Request, Response, Router, reply
from tv_apps_library import FOLDERS, LISTS, ROOT_ID, TICKS, VIEW_KINDS, Item, clean_id, item_id, plain, same
from tv_apps_store import Play
from tv_apps_system import language_name

LATEST = 20                                     # what the real server sends when no limit is given


# -- what every handler needs ------------------------------------------------
def shelf(service: Any, request: Request) -> dto.Shelf:
    """This person's view. An app may only ask for the person it signed in as."""
    for asked in (request.args.get("user", ""), request.q("userId")):
        if asked and clean_id(asked) != request.session.user.id:
            raise HttpError(403, "That is somebody else's list")
    return dto.Shelf(service, request.session)


def wanted(tree: Any, value: object) -> Item:
    item = tree.items.get(clean_id(value))
    if item is None and not re.fullmatch("[0-9a-f]{32}", clean_id(value)):
        raise HttpError(400, "That is not an item id")
    if item is None:
        raise HttpError(404, "That item is not in the library")
    return item


def writer(here: dto.Shelf, request: Request) -> dto.Dto:
    return dto.Dto(here, request.q_list("fields"), images=request.q_bool("enableImages") is not False,
                   user=request.q_bool("enableUserData") is not False, image_types=request.q_list("enableImageTypes"))


def page(items: Sequence[Any], request: Request) -> Sequence[Any]:
    start, limit = max(0, request.q_int("startIndex") or 0), request.q_int("limit")
    return items[start:] if limit is None or limit < 0 else items[start:start + limit]


def result(rows: Sequence[Any], request: Request, make: Callable[[Iterable[Any]], list[dict]]) -> Response:
    shown = page(rows, request)
    counted = request.q_bool("enableTotalRecordCount") is not False
    return reply({"Items": make(shown), "TotalRecordCount": len(rows if counted else shown),
                  "StartIndex": max(0, request.q_int("startIndex") or 0)})


def nothing(_service: Any, _request: Request) -> Response:
    return reply({"Items": [], "TotalRecordCount": 0, "StartIndex": 0})


def no_list(_service: Any, _request: Request) -> Response:
    return reply([])


# -- filters -------------------------------------------------------------------
Test = Callable[[Item], bool]


def _lower(request: Request, name: str) -> set[str]:
    return {value.lower() for value in request.q_list(name)}


def _ids(request: Request, *names: str) -> set[str]:
    return {clean_id(value) for name in names for value in request.q_list(name)}


def _media(item: Item) -> str:
    return item.media.lower() or ("audio" if item.kind == "Audio" else "unknown" if item.kind in FOLDERS else "video")


def tests(here: dto.Shelf, request: Request) -> list[Test]:
    """One test per filter the app sent. A filter on something this library never has matches nothing."""
    found: list[Test] = []
    add = found.append

    def flag(name: str, test: Test) -> None:
        asked = request.q_bool(name)
        if asked is not None:
            add(lambda i: test(i) is asked)

    def member(name: str, values: Callable[[Item], Iterable[str]], read: Callable = _lower) -> None:
        asked = read(request, name)
        if asked:
            add(lambda i: not asked.isdisjoint(values(i)))

    member("includeItemTypes", lambda i: (i.kind.lower(),))
    member("mediaTypes", lambda i: (_media(i),))
    member("genres", lambda i: (g.lower() for g in i.genres))
    member("genreIds", lambda i: map(dto.genre_id, i.genres), _ids)
    member("years", lambda i: (str(i.year),))
    member("ids", lambda i: (i.id,), _ids)
    member("albumIds", lambda i: (i.album,), _ids)
    member("albums", lambda i: (_name(here, i.album),))
    member("artists", lambda i: (a.lower() for a in _credits(i)))
    for name in ("artistIds", "albumArtistIds", "contributingArtistIds"):
        member(name, lambda i: (item_id("MusicArtist", same(a)) for a in _credits(i)), _ids)
    pictures = _lower(request, "imageTypes")
    if pictures:
        with_one = frozenset[str]().union(*(tv_apps_images.having(here.service, kind)
                                            for kind in tv_apps_images.TYPES if kind.lower() in pictures))
        add(lambda i: i.id in with_one)
    for name in ("audioLanguages", "subtitleLanguages"):
        member(name, partial(_languages, here, stream=name[:-9]))
    for name in ("studios", "studioIds", "person", "personIds", "tags", "officialRatings", "seriesStatus"):
        if request.q_list(name):
            add(lambda _i: False)
    excluded = _lower(request, "excludeItemTypes")
    if excluded:
        add(lambda i: i.kind.lower() not in excluded)
    dropped = _ids(request, "excludeItemIds")
    if dropped:
        add(lambda i: i.id not in dropped)
    if request.q_list("videoTypes") and "videofile" not in _lower(request, "videoTypes"):
        add(lambda _i: False)

    asked = _lower(request, "filters")
    for name, test in (("isfolder", lambda i: i.kind in FOLDERS), ("isnotfolder", lambda i: i.kind not in FOLDERS),
                       ("isplayed", here.played), ("isunplayed", lambda i: not here.played(i)),
                       ("isfavorite", lambda i: here.play(i).favourite), ("isresumable", lambda i: _started(here, i)),
                       ("likes", lambda i: here.play(i).favourite),
                       ("isfavoriteorlikes", lambda i: here.play(i).favourite), ("dislikes", lambda _i: False)):
        if name in asked:
            add(test)
    flag("isPlayed", here.played)
    flag("isFavorite", lambda i: here.play(i).favourite)
    flag("isMovie", lambda i: i.kind == "Movie")
    flag("isSeries", lambda i: i.kind == "Series")
    flag("isHd", lambda i: _sized("height", 1, dto.HD, i))
    flag("is4K", lambda i: _sized("width", 1, 3800, i))
    if request.q_bool("hasSubtitles") is not None:
        with_text = tv_apps_images.having(here.service, "Subtitles")
        flag("hasSubtitles", lambda i: i.id in with_text)
    flag("hasTrailer", lambda i: any(e.kind == "Trailer" for e in here.tree.extras.get(i.id, ())))
    flag("hasSpecialFeature", lambda i: any(e.kind != "Trailer" for e in here.tree.extras.get(i.id, ())))
    for name in ("hasThemeSong", "hasThemeVideo", "hasOverview", "hasImdbId", "hasTmdbId", "hasTvdbId", "isMissing",
                 "isUnaired", "is3D", "isLocked", "isPlaceHolder", "hasOfficialRating", "hasParentalRating",
                 "isNews", "isKids", "isSports"):
        flag(name, lambda _i: False)
    for name, field in (("indexNumber", "index"), ("parentIndexNumber", "group")):
        number = request.q_int(name)
        if number is not None:
            add(partial(_equals, field, number))
    for name, side, sign in (("minWidth", "width", 1), ("maxWidth", "width", -1),
                             ("minHeight", "height", 1), ("maxHeight", "height", -1)):
        number = request.q_int(name)
        if number is not None:
            add(partial(_sized, side, sign, number))
    if request.q("minCommunityRating") or request.q("minCriticRating"):
        add(lambda _i: False)
    for name, sign in (("minPremiereDate", 1), ("maxPremiereDate", -1)):
        when = _date(request.q(name))
        if when is not None:
            year = datetime.datetime.fromtimestamp(when, datetime.timezone.utc).year
            add(partial(_dated, sign, year))
    changed = _date(request.q("minDateLastSaved"))
    if changed is not None:
        add(partial(_since, changed))
    first, least, less = (plain(request.q(n)) for n in ("nameStartsWith", "nameStartsWithOrGreater", "nameLessThan"))
    if first:
        add(lambda i: i.sort.startswith(first) or here.tree.plain.get(i.id, "").startswith(first))
    if least:
        add(lambda i: i.sort >= least)
    if less:
        add(lambda i: i.sort < less)
    return found


def _credits(item: Item) -> tuple[str, ...]:
    return (*item.artists, item.album_artist) if item.album_artist else item.artists


def _name(here: dto.Shelf, ident: str) -> str:
    found = here.tree.items.get(ident)
    return found.name.lower() if found else ""


def _started(here: dto.Shelf, item: Item) -> bool:
    return here.play(item).position > 0


def _equals(field: str, number: int, item: Item) -> bool:
    return getattr(item, field) == number


def _sized(side: str, sign: int, number: int, item: Item) -> bool:
    size = item.row[side] if item.row else None
    return size is not None and size > 0 and sign * size >= sign * number


def _dated(sign: int, year: int, item: Item) -> bool:
    return item.year is not None and sign * item.year >= sign * year


def _since(when: float, item: Item) -> bool:
    return item.added >= when


def _languages(here: dto.Shelf, item: Item, stream: str) -> set[str]:
    return {(s.get("tags") or {}).get("language", "und").lower() for f in here.tree.files(item)
            for s in here.service.library.facts(f).get("streams") or () if s.get("codec_type") == stream}


def _date(text: str) -> float | None:
    """ISO 8601 as apps write it, down to the seven digits .NET uses."""
    if not text:
        return None
    head, dot, tail = text.strip().replace("Z", "+00:00").partition(".")
    if dot:
        digits = tail[:len(tail) - len(tail.lstrip("0123456789"))]
        head += "." + digits[:6].ljust(6, "0") + tail[len(digits):]
    try:
        when = datetime.datetime.fromisoformat(head)
        return (when if when.tzinfo else when.replace(tzinfo=datetime.timezone.utc)).timestamp()
    except (ValueError, OverflowError):
        raise HttpError(400, "That is not a date") from None


# -- order ---------------------------------------------------------------------
def _sorters(here: dto.Shelf) -> dict[str, Callable[[Item], Any]]:
    def series_name(item: Item) -> str:
        series = here.tree.items.get(item.series)
        return series.sort if series else item.sort

    return {
        "sortname": lambda i: i.sort, "name": lambda i: i.sort, "datecreated": lambda i: i.added,
        "datelastcontentadded": lambda i: i.added, "productionyear": lambda i: i.year or 0,
        "premieredate": lambda i: i.year or 0, "startdate": lambda i: i.year or 0, "runtime": lambda i: i.ticks,
        "dateplayed": lambda i: here.play(i).last or 0.0, "playcount": lambda i: here.play(i).count,
        "seriesdateplayed": lambda i: here.play(i).last or 0.0,
        "isfolder": lambda i: i.kind not in FOLDERS, "isplayed": here.played, "isunplayed": lambda i: not here.played(i),
        "isfavoriteorliked": lambda i: not here.play(i).favourite, "seriessortname": series_name,
        "album": lambda i: _name(here, i.album), "albumartist": lambda i: plain(i.album_artist),
        "artist": lambda i: plain(i.artists[0]) if i.artists else "",
        "parentindexnumber": lambda i: i.group if i.group is not None else -1,
        "indexnumber": lambda i: i.index if i.index is not None else -1,
        "airedepisodeorder": lambda i: (i.group or 0, i.index or 0),
        "videobitrate": lambda i: i.row["size"] / i.row["duration"] if i.row and i.row["duration"] else 0,
    }


def ordered(here: dto.Shelf, items: Iterable[Item], request: Request, default: str = "") -> list[Item]:
    rows, known = list(items), _sorters(here)
    names = [n.lower() for n in request.q_list("sortBy")] or ([default] if default else [])
    directions = [d.lower().startswith("desc") for d in request.q_list("sortOrder")] or [False]
    for at in reversed(range(len(names))):      # stable sorts, least important first
        if names[at] == "random":
            random.shuffle(rows)  # an order to browse in, not a secret
        elif names[at] in known:
            rows.sort(key=known[names[at]], reverse=directions[min(at, len(directions) - 1)])
    return rows


# -- lists -----------------------------------------------------------------------
def _under(here: dto.Shelf, request: Request) -> tuple[Iterable[Item], bool]:
    """What the request looks through, and whether that came as an order of its own."""
    tree, parent = here.tree, clean_id(request.q("parentId"))
    deep = request.q_bool("recursive") is True
    if request.q_list("ids"):
        found = (tree.items.get(clean_id(value)) for value in request.q_list("ids"))
        return [item for item in found if item], True
    if not parent or parent == ROOT_ID:
        if deep:
            return (i for i in tree.listed if i.kind not in VIEW_KINDS), False
        # A search means the whole house even without "recursive".
        return ((i for i in tree.listed if i.kind not in VIEW_KINDS), False) if request.q("searchTerm") \
            else (tree.views, True)
    above = tree.items.get(parent)
    if above is None:
        return [i for i in tree.listed if parent in {dto.genre_id(g) for g in i.genres}], False
    if not deep:
        return tree.children.get(above.id, ()), True
    if above.kind in VIEW_KINDS:
        if _lower(request, "includeItemTypes") == {"boxset"} and above.id != tv_apps_lists.COLLECTIONS:
            return tv_apps_lists.reaching(tree, above), False
        return (i for i in tree.listed if i.view == above.id), False
    return tree.below(above), False


def _inside(here: dto.Shelf, above: Item) -> Iterable[Item]:
    """Everything under an item. The view of a person's lists holds the lists, not what is in them."""
    lists = above.kind == "UserView" or above.id == tv_apps_lists.COLLECTIONS
    return here.tree.children[above.id] if lists else here.tree.below(above)


def search(here: dto.Shelf, items: Iterable[Item], term: str) -> list[Item]:
    """Names holding every word, best first: the whole name, its beginning, a word's beginning, elsewhere."""
    text = " ".join(plain(term).split())
    words = text.split()
    found = []
    for item in items:
        name = here.tree.plain.get(item.id) or plain(item.name)
        if not all(word in name for word in words):
            continue
        rank = (0 if name == text else 1 if name.startswith(text) or item.sort.startswith(text)
                else 2 if f" {text}" in name else 3 if text in name else 4)
        found.append((rank, item))
    return [item for _rank, item in sorted(found, key=lambda pair: (pair[0], pair[1].sort))]


def _beside(rows: list[Item], ident: str) -> list[Item]:
    """The item with its neighbours, for the previous and next buttons."""
    at = next((n for n, item in enumerate(rows) if item.id == ident), None)
    return [] if at is None else rows[max(0, at - 1):at + 2]


def select(here: dto.Shelf, request: Request) -> list[Item]:
    source, own_order = _under(here, request)
    checks = tests(here, request)
    rows = [item for item in source if all(check(item) for check in checks)]
    if request.q("searchTerm").strip():
        rows = search(here, rows, request.q("searchTerm"))
        own_order = True
    if not own_order and not request.q_list("sortBy"):
        rows.sort(key=lambda i: (i.sort, i.name, i.id))
    rows = ordered(here, rows, request)
    if request.q("adjacentTo"):
        rows = _beside(rows, clean_id(request.q("adjacentTo")))
    return rows


def items(service: Any, request: Request) -> Response:
    here = shelf(service, request)
    return result(select(here, request), request, writer(here, request).many)


def _genre(here: dto.Shelf, value: str) -> tuple[str, str] | None:
    """Kind and name when the id is a genre's: apps open one like any other item."""
    ident = clean_id(value)
    if ident in here.tree.items:
        return None
    return next((("MusicGenre" if item.kind in dto.MUSIC else "Genre", name) for item in here.tree.listed
                 for name in item.genres if dto.genre_id(name) == ident), None)


def one(service: Any, request: Request) -> Response:
    here = shelf(service, request)
    genre = _genre(here, request.args["id"])
    if genre:
        return reply(dto.by_name(service, *genre))
    return reply(dto.Dto(here, None, deep=True).one(wanted(here.tree, request.args["id"])))


def root(service: Any, request: Request) -> Response:
    here = shelf(service, request)
    return reply(dto.Dto(here, None).one(wanted(here.tree, ROOT_ID)))


def views(service: Any, request: Request) -> Response:
    here = shelf(service, request)
    rows = here.tree.views
    return reply({"Items": dto.Dto(here, None).many(rows), "TotalRecordCount": len(rows), "StartIndex": 0})


def grouping(service: Any, request: Request) -> Response:
    return reply([{"Name": v.name, "Id": v.id} for v in shelf(service, request).tree.views
                  if v.kind == "CollectionFolder" and v.id != tv_apps_lists.COLLECTIONS])


def ancestors(service: Any, request: Request) -> Response:
    here = shelf(service, request)
    if _genre(here, request.args["id"]):
        return no_list(service, request)
    item, above = wanted(here.tree, request.args["id"]), []
    while item.parent and (item := here.tree.items[item.parent]):
        above.append(item)
    return reply(dto.Dto(here, None).many(above))


def counts(service: Any, request: Request) -> Response:
    here = shelf(service, request)
    liked = request.q_bool("isFavorite")
    chosen = [i for i in here.tree.listed if i.kind not in VIEW_KINDS
              and (liked is None or here.play(i).favourite is liked)]
    return reply({**dto.counts(chosen), "BoxSetCount": sum(i.kind == "BoxSet" for i in chosen), "BookCount": 0,
                  "ItemCount": len(chosen)})


# -- the home page ---------------------------------------------------------------
def latest(service: Any, request: Request) -> Response:
    """Newest first, watched ones left out; new episodes and songs stand together as their series or album."""
    here = shelf(service, request)
    parent = clean_id(request.q("parentId"))
    if parent and parent not in here.tree.items:
        raise HttpError(404)
    played, limit = request.q_bool("isPlayed"), request.q_int("limit")
    limit = LATEST if limit is None else max(0, min(limit, 1000))
    group = request.q_bool("groupItems") is not False
    inside = _inside(here, here.tree.items[parent]) if parent else here.tree.listed
    kinds = _lower(request, "includeItemTypes")
    files = [i for i in inside if i.key and here.play(i).played is bool(played)
             and (not kinds or i.kind.lower() in kinds)]
    files.sort(key=lambda i: i.added, reverse=True)
    chosen: dict[str, list[Item]] = {}
    for item in files:
        key = (item.series or item.album or item.id) if group else item.id
        if key not in chosen and len(chosen) >= limit:
            break
        chosen.setdefault(key, []).append(item)
    make = writer(here, request)
    rows = []
    for key, members in chosen.items():
        several = len(members) > 1 or members[0].kind == "Audio"
        row = make.one(here.tree.items[key] if several else members[0])
        if several and here.tree.items[key].kind in FOLDERS:
            row["ChildCount"] = len(members)
        rows.append(row)
    return reply(rows)


def resume(service: Any, request: Request) -> Response:
    here = shelf(service, request)
    parent = clean_id(request.q("parentId"))
    source = _inside(here, here.tree.items[parent]) if parent in here.tree.items else here.tree.listed
    checks = tests(here, request)
    rows = [i for i in source if i.key and _started(here, i) and all(check(i) for check in checks)]
    if request.q("searchTerm").strip():
        rows = search(here, rows, request.q("searchTerm"))
    rows.sort(key=lambda i: here.play(i).last or 0.0, reverse=True)
    return result(rows, request, writer(here, request).many)


def _next(here: dto.Shelf, series: Item, *, resumable: bool, again: bool, first: bool) -> tuple[float, Item] | None:
    """The episode after the furthest one watched, with when this person last watched the series."""
    episodes = [e for e in here.tree.files(series) if e.group]     # specials never come up by themselves
    plays = [here.play(e) for e in episodes]
    last = max((p.last or 0.0 for p in plays), default=0.0)
    if not episodes or not (last or first):
        return None
    if again:
        recent = max(range(len(plays)), key=lambda n: (plays[n].last or 0.0) if plays[n].played else -1.0)
        after = recent + 1 if plays[recent].played else 0
        chosen = episodes[after] if after < len(episodes) else None
    else:
        after = max((n + 1 for n, p in enumerate(plays) if p.played), default=0)
        chosen = next((e for e, p in zip(episodes[after:], plays[after:]) if not p.played), None)
    if chosen is None or (not resumable and _started(here, chosen)):
        return None
    return last, chosen


def next_up(service: Any, request: Request) -> Response:
    here = shelf(service, request)
    only, parent = clean_id(request.q("seriesId")), here.tree.items.get(clean_id(request.q("parentId")))
    if only:
        series = [i for i in (here.tree.items.get(only),) if i and i.kind == "Series"]
    else:
        series = [i for i in (_inside(here, parent) if parent else here.tree.listed) if i.kind == "Series"]
        if parent and parent.kind == "Series":
            series = [parent]
    cutoff = _date(request.q("nextUpDateCutoff")) or 0.0
    resumable = request.q_bool("enableResumable") is not False
    again = request.q_bool("enableRewatching") is True
    found = [pair for s in series
             if (pair := _next(here, s, resumable=resumable, again=again, first=bool(only))) and pair[0] >= cutoff]
    found.sort(key=lambda pair: pair[0], reverse=True)
    return result([item for _last, item in found], request, writer(here, request).many)


def suggestions(service: Any, request: Request) -> Response:
    here = shelf(service, request)
    kinds, media = _lower(request, "type"), _lower(request, "mediaType")
    rows = [i for i in here.tree.listed if i.kind in ("Movie", "Series", "MusicAlbum", "Audio", "Episode")
            and (i.kind.lower() in kinds if kinds else i.kind in ("Movie", "Series"))
            and (not media or _media(i) in media) and not here.played(i)]
    random.shuffle(rows)  # an order to browse in, not a secret
    return result(rows, request, writer(here, request).many)


# -- series ------------------------------------------------------------------------
def _series(here: dto.Shelf, request: Request) -> Item:
    series = wanted(here.tree, request.args["id"])
    if series.kind in ("Season", "Episode"):
        series = here.tree.items[series.series]
    if series.kind != "Series":
        raise HttpError(404)
    return series


def seasons(service: Any, request: Request) -> Response:
    here = shelf(service, request)
    rows = list(here.tree.children.get(_series(here, request).id, ()))
    special = request.q_bool("isSpecialSeason")
    if special is not None:
        rows = [s for s in rows if (s.index == 0) is special]
    if request.q_bool("isMissing"):
        rows = []
    return result(rows, request, writer(here, request).many)


def episodes(service: Any, request: Request) -> Response:
    here = shelf(service, request)
    series, season, number = _series(here, request), clean_id(request.q("seasonId")), request.q_int("season")
    rows = [e for e in here.tree.files(series)
            if (not season or e.season == season) and (number is None or e.group == number)]
    if request.q_bool("isMissing"):
        rows = []
    if request.q_list("sortBy"):
        rows = ordered(here, rows, request)
    start = clean_id(request.q("startItemId"))
    if start:
        at = next((n for n, e in enumerate(rows) if e.id == start), len(rows))
        rows = rows[at:]
    near = clean_id(request.q("adjacentTo"))
    if near:
        rows = _beside(rows, near)
    return result(rows, request, writer(here, request).many)


# -- around one item ----------------------------------------------------------------
def similar(service: Any, request: Request) -> Response:
    """Same kind of thing sharing the most genres."""
    here = shelf(service, request)
    item = wanted(here.tree, request.args["id"])
    genres = {g.lower() for g in item.genres}
    scored = [(len(genres & {g.lower() for g in other.genres}), other) for other in here.tree.listed
              if other.kind == item.kind and other.id != item.id] if genres and item.kind not in LISTS else []
    rows = [other for score, other in sorted((p for p in scored if p[0]), key=lambda p: -p[0])]
    return result(rows, request, writer(here, request).many)


def extras(kind: str) -> Callable[[Any, Request], Response]:
    def handler(service: Any, request: Request) -> Response:
        here = shelf(service, request)
        item = wanted(here.tree, request.args["id"])
        return reply(dto.Dto(here, None).many(
            e for e in here.tree.extras.get(item.id, ()) if (e.kind == "Trailer") is (kind == "Trailer")))
    return handler


def theme(service: Any, request: Request) -> Response:
    here = shelf(service, request)
    owner = wanted(here.tree, request.args["id"]).id
    none = {"OwnerId": owner, "Items": [], "TotalRecordCount": 0, "StartIndex": 0}
    path = request.path.lower()
    if path.endswith("thememedia"):
        return reply({"ThemeVideosResult": none, "ThemeSongsResult": none, "SoundtrackSongsResult": none})
    return reply(none)


def like(tree: Any, item: Item) -> list[Item]:
    """Songs like this one: the same album, artist or genre, shuffled, the chosen one first."""
    own = [i for i in tree.files(item) if i.kind == "Audio"]
    sounds = {word for i in own for word in (i.album, *_credits(i), *i.genres)} - {""}
    rest = [i for i in tree.listed if i.kind == "Audio" and i not in own
            and sounds.intersection((i.album, *_credits(i), *i.genres))]
    random.shuffle(rest)  # an order to listen in, not a secret
    return own + rest


def mix(service: Any, request: Request) -> Response:
    here = shelf(service, request)
    return result(like(here.tree, wanted(here.tree, request.args["id"])), request, writer(here, request).many)


def hints(service: Any, request: Request) -> Response:
    here = shelf(service, request)
    parent = here.tree.items.get(clean_id(request.q("parentId")))
    source = _inside(here, parent) if parent else here.tree.listed
    checks = tests(here, request)
    rows = search(here, (i for i in source if i.kind not in VIEW_KINDS and all(c(i) for c in checks)),
                  request.q("searchTerm")) if request.q("searchTerm").strip() \
        and request.q_bool("includeMedia") is not False else []
    make = dto.Dto(here, ("PrimaryImageAspectRatio",), user=False)
    names = {"Name": "Name", "IndexNumber": "IndexNumber", "ParentIndexNumber": "ParentIndexNumber",
             "ProductionYear": "ProductionYear", "Type": "Type", "RunTimeTicks": "RunTimeTicks",
             "MediaType": "MediaType", "SeriesName": "Series", "Album": "Album", "AlbumId": "AlbumId",
             "AlbumArtist": "AlbumArtist", "PrimaryImageAspectRatio": "PrimaryImageAspectRatio"}
    found = []
    for item in page(rows, request):
        full = make.one(item)
        hint = {"ItemId": item.id, "Id": item.id, "Artists": full.get("Artists", []), "ChannelId": None,
                **{new: full[old] for old, new in names.items() if old in full}}
        if full["IsFolder"]:
            hint["IsFolder"] = True
        if full["ImageTags"].get("Primary"):
            hint["PrimaryImageTag"] = full["ImageTags"]["Primary"]
        if full["ImageTags"].get("Thumb"):
            hint["ThumbImageTag"], hint["ThumbImageItemId"] = full["ImageTags"]["Thumb"], item.id
        if full["BackdropImageTags"]:
            hint["BackdropImageTag"], hint["BackdropImageItemId"] = full["BackdropImageTags"][0], item.id
        found.append(hint)
    return reply({"SearchHints": found, "TotalRecordCount": len(rows)})


# -- playlists and collections, to look at and play -----------------------------------
def _playlist(service: Any, request: Request) -> tuple[dto.Shelf, Item]:
    here = shelf(service, request)
    found = here.tree.items.get(clean_id(request.args["id"]))
    if found is None or found.kind != "Playlist":
        raise HttpError(404, "Playlist not found")      # the same for somebody else's as for none
    return here, found


def playlist(service: Any, request: Request) -> Response:
    here, found = _playlist(service, request)
    return reply({"OpenAccess": False, "Shares": [], "ItemIds": [i.id for i in here.tree.children[found.id]]})


def playlist_items(service: Any, request: Request) -> Response:
    here, found = _playlist(service, request)
    write = writer(here, request).one
    return result(here.tree.children[found.id], request,
                  lambda some: [{**write(item), "PlaylistItemId": item.id} for item in some])


def playlist_people(service: Any, request: Request) -> Response:
    _playlist(service, request)
    return reply([])


def playlist_person(service: Any, request: Request) -> Response:
    """Apps hide their buttons for changing a playlist when it cannot be edited."""
    _playlist(service, request)
    return reply({"UserId": request.session.user.id, "CanEdit": False})


def collections(service: Any, request: Request) -> Response:
    here = shelf(service, request)
    rows = tv_apps_lists.holding(here.tree, wanted(here.tree, request.args["id"]))
    return result(rows, request, writer(here, request).many)


# -- names that stand for lists -------------------------------------------------------
def _names(kind: str, values: Callable[[Item], Iterable[str]]) -> Callable[[Any, Request], Response]:
    def handler(service: Any, request: Request) -> Response:
        here = shelf(service, request)
        parent = clean_id(request.q("parentId"))
        inside = _scope(here, parent, _lower(request, "includeItemTypes"), _lower(request, "excludeItemTypes"))
        found = {same(name): str(name) for item in inside for name in values(item)}
        term, first = same(request.q("searchTerm")), same(request.q("nameStartsWith"))
        names = sorted((n for key, n in found.items() if term in key and key.startswith(first)), key=plain,
                       reverse=request.q("sortOrder").lower().startswith("desc"))
        return result(names, request, lambda some: [dto.by_name(service, kind, name) for name in some])
    return handler


def _scope(here: dto.Shelf, parent: str, kinds: set[str], excluded: set[str]) -> list[Item]:
    above = here.tree.items.get(parent)
    source = _inside(here, above) if above else here.tree.listed
    return [i for i in source if (not kinds or i.kind.lower() in kinds) and i.kind.lower() not in excluded]


def named(kind: str) -> Callable[[Any, Request], Response]:
    def handler(service: Any, request: Request) -> Response:
        here, key = shelf(service, request), same(request.args["name"])
        def holds(item: Item) -> str:
            names = (str(item.year or ""),) if kind == "Year" else item.genres
            return next((name for name in names if name and same(name) == key), "")

        inside = [item for item in here.tree.listed if holds(item)]
        if not inside:
            raise HttpError(404)
        return reply({**dto.by_name(service, kind, holds(inside[0])), **dto.counts(inside), "ChildCount": len(inside)})
    return handler


def artists(service: Any, request: Request) -> Response:
    here = shelf(service, request)
    checks = tests(here, request)
    above = here.tree.items.get(clean_id(request.q("parentId")))
    known = here.tree.below(above) if above else here.tree.listed
    if not above and not request.path.lower().rstrip("/").endswith("albumartists"):
        known = sorted(here.tree.items.values(), key=lambda i: i.sort)
    rows = [i for i in known if i.kind == "MusicArtist" and all(check(i) for check in checks)]
    if request.q("searchTerm").strip():
        rows = search(here, rows, request.q("searchTerm"))
    return result(ordered(here, rows, request), request, writer(here, request).many)


def artist(service: Any, request: Request) -> Response:
    here = shelf(service, request)
    return reply(dto.Dto(here, None).one(wanted(here.tree, item_id("MusicArtist", same(request.args["name"])))))


def filters(service: Any, request: Request) -> Response:
    here = shelf(service, request)
    inside = _scope(here, clean_id(request.q("parentId")), _lower(request, "includeItemTypes"), set())
    genres = sorted({g for i in inside for g in i.genres}, key=plain)
    if not request.path.lower().rstrip("/").endswith("filters2"):
        return reply({"Genres": genres, "Tags": [], "OfficialRatings": [],
                      "Years": sorted({i.year for i in inside if i.year})})
    audio, subtitles = _spoken(here, inside, (clean_id(request.q("parentId")), *sorted(_lower(request, "includeItemTypes"))))
    return reply({"Genres": [{"Name": g, "Id": dto.genre_id(g)} for g in genres], "Tags": [],
                  "AudioLanguages": audio, "SubtitleLanguages": subtitles})


def _spoken(here: dto.Shelf, inside: list[Item], note: tuple[str, ...]) -> tuple[list[dict], list[dict]]:
    """Languages on offer. Reading every file's tracks takes a moment, so one answer is kept per tree."""
    kept: Any = here.tree.notes.get(note)
    if kept is None:
        found: dict[str, Counter] = {"audio": Counter(), "subtitle": Counter()}
        for item in inside:
            for file in here.tree.files(item):
                for stream in here.service.library.facts(file).get("streams") or ():
                    code = (stream.get("tags") or {}).get("language", "").lower()
                    if code and code != "und" and stream.get("codec_type") in found:
                        found[stream["codec_type"]][code] += 1
        kept = here.tree.notes[note] = tuple(
            [{"Name": f"{language_name(code)} ({code})", "Value": code}
             for code in sorted(found[kind], key=language_name)]
            for kind in ("audio", "subtitle"))
    return kept


# -- watched and favourite --------------------------------------------------------------
def _tell(service: Any, request: Request, changed: list[Item]) -> None:
    service.sessions.user_data_changed(request.session.user.id, [i.id for i in changed])


def _changed(service: Any, request: Request, item: Item, files: list[Item]) -> Response:
    here = dto.Shelf(service, request.session)
    above = {ident for f in files for ident in (f.season, f.series) if ident}
    _tell(service, request, [*files, *(here.tree.items[i] for i in above if i in here.tree.items)])
    return reply(here.user_data(item))


def mark(played: bool) -> Callable[[Any, Request], Response]:
    def handler(service: Any, request: Request) -> Response:
        here = shelf(service, request)
        item = wanted(here.tree, request.args["id"])
        files = list(here.tree.files(item))
        when = _date(request.q("datePlayed")) or datetime.datetime.now(datetime.timezone.utc).timestamp()
        service.store.put_plays(request.session.user.id, [
            replace(old, position=0.0, played=played, count=old.count + 1 if played else 0,
                    last=when if played else None) for old in map(here.play, files)])
        return _changed(service, request, item, files)
    return handler


def favourite(liked: bool) -> Callable[[Any, Request], Response]:
    def handler(service: Any, request: Request) -> Response:
        item = wanted(shelf(service, request).tree, request.args["id"])
        service.store.update_play(request.session.user.id, item.saved_as, favourite=liked)
        return _changed(service, request, item, [item])
    return handler


def get_user_data(service: Any, request: Request) -> Response:
    here = shelf(service, request)
    return reply(here.user_data(wanted(here.tree, request.args["id"])))


def set_user_data(service: Any, request: Request) -> Response:
    here, body = shelf(service, request), request.json()
    item = wanted(here.tree, request.args["id"])
    changes: dict[str, Any] = {}
    ticks, count = body.get("PlaybackPositionTicks"), body.get("PlayCount")
    if type(ticks) is int and ticks >= 0:
        changes["position"] = ticks / TICKS
    if type(count) is int and 0 <= count < 2**31:
        changes["count"] = count
    for sent, name in (("Played", "played"), ("IsFavorite", "favourite")):
        if isinstance(body.get(sent), bool):
            changes[name] = body[sent]
    if isinstance(body.get("LastPlayedDate"), str):
        changes["last"] = _date(body["LastPlayedDate"])
    service.store.put_play(request.session.user.id, replace(here.play(item) or Play(item.saved_as), **changes))
    return _changed(service, request, item, [item])


def rating(service: Any, request: Request) -> Response:
    """A thumbs up is the nearest thing here to a favourite."""
    likes = request.q_bool("likes")
    if request.method == "DELETE" or likes is None:
        return get_user_data(service, request)
    return favourite(likes)(service, request)


def register(router: Router) -> None:
    get, tv = lambda handler, *paths: _add(router, "GET", handler, paths), "/Users/{user}/Items"
    get(items, "/Items", tv)
    get(one, "/Items/{id}", tv + "/{id}")
    get(root, "/Items/Root", tv + "/Root")
    get(views, "/UserViews", "/Users/{user}/Views")
    get(grouping, "/UserViews/GroupingOptions", "/Users/{user}/GroupingOptions")
    get(views, "/Library/MediaFolders")
    get(counts, "/Items/Counts")
    get(latest, "/Items/Latest", tv + "/Latest")
    get(resume, "/UserItems/Resume", tv + "/Resume")
    get(suggestions, "/Items/Suggestions", "/Users/{user}/Suggestions")
    get(next_up, "/Shows/NextUp")
    get(nothing, "/Shows/Upcoming", "/Persons", "/Studios", "/Trailers", "/MediaSegments/{id}",
        "/Items/{id}/Intros", tv + "/{id}/Intros")
    get(no_list, "/Movies/Recommendations", "/Items/{id}/ExternalIdInfos", "/Items/{id}/CriticReviews")
    get(seasons, "/Shows/{id}/Seasons")
    get(episodes, "/Shows/{id}/Episodes")
    get(ancestors, "/Items/{id}/Ancestors")
    for name in ("Items", "Movies", "Shows", "Trailers", "Albums", "Artists"):
        get(similar, f"/{name}/{{id}}/Similar")
    for name in ("Items", "Albums", "Artists", "Songs"):
        get(mix, f"/{name}/{{id}}/InstantMix")
    get(theme, *(f"/Items/{{id}}/Theme{name}" for name in ("Media", "Songs", "Videos")))
    get(extras("Video"), "/Items/{id}/SpecialFeatures", tv + "/{id}/SpecialFeatures")
    get(extras("Trailer"), "/Items/{id}/LocalTrailers", tv + "/{id}/LocalTrailers")
    get(playlist, "/Playlists/{id}")
    get(playlist_items, "/Playlists/{id}/Items")
    get(playlist_people, "/Playlists/{id}/Users")
    get(playlist_person, "/Playlists/{id}/Users/{user}")
    get(collections, "/Items/{id}/Collections")
    get(hints, "/Search/Hints")
    get(_names("Genre", lambda i: i.genres), "/Genres")
    get(_names("MusicGenre", lambda i: i.genres if i.kind == "Audio" else ()), "/MusicGenres")
    get(_names("Year", lambda i: (str(i.year),) if i.year else ()), "/Years")
    get(named("Genre"), "/Genres/{name}")
    get(named("MusicGenre"), "/MusicGenres/{name}")
    get(named("Year"), "/Years/{name}")
    get(artists, "/Artists", "/Artists/AlbumArtists")
    get(artist, "/Artists/{name}")
    get(filters, "/Items/Filters", "/Items/Filters2")
    get(get_user_data, "/UserItems/{id}/UserData", tv + "/{id}/UserData")
    for verb, state in (("POST", True), ("DELETE", False)):
        router.add(verb, "/UserPlayedItems/{id}", mark(state))
        router.add(verb, "/Users/{user}/PlayedItems/{id}", mark(state))
        router.add(verb, "/UserFavoriteItems/{id}", favourite(state))
        router.add(verb, "/Users/{user}/FavoriteItems/{id}", favourite(state))
        router.add(verb, "/UserItems/{id}/Rating", rating)
        router.add(verb, tv + "/{id}/Rating", rating)
    router.add("POST", "/UserItems/{id}/UserData", set_user_data)
    router.add("POST", tv + "/{id}/UserData", set_user_data)
    tv_apps_images.register(router)


def _add(router: Router, method: str, handler: Any, paths: Iterable[str]) -> None:
    for path in paths:
        router.add(method, path, handler)
