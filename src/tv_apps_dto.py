"""Library items in the shape Jellyfin apps read.

A list sends only what every tile needs; more is added per name in ``fields``, and a single item
sends everything, exactly as the real server was seen to do.
"""
from __future__ import annotations

import datetime
from collections.abc import Collection, Iterable
from functools import lru_cache
from typing import Any

import chapters
import tv_apps_images as pictures
import tv_apps_lists
import tv_apps_media
import tv_apps_playback
from tv_apps_library import FOLDERS, ROOT_ID, TICKS, VIEW_KINDS, Item, Snapshot, item_id, same, sort_name
from tv_apps_store import Play

HD = 720                                        # lines
NEVER = "0001-01-01T00:00:00.0000000Z"
_COLLECTION = {item_id("CollectionFolder", kind): kind for kind in ("movies", "tvshows", "music", "boxsets")}
_COUNTED = ("Trailer", "Movie", "Series", "Program", "Episode", "Song", "Album", "Artist", "MusicVideo")
_COUNT_KIND = {"Audio": "Song", "MusicAlbum": "Album", "MusicArtist": "Artist"}


def iso(seconds: float | None) -> str | None:
    if seconds is None:
        return None
    try:
        when = datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc)
    except (OverflowError, ValueError, OSError):
        return NEVER
    return when.strftime("%Y-%m-%dT%H:%M:%S.") + f"{when.microsecond:06d}0Z"


def dashed(ident: str) -> str:
    return "-".join((ident[:8], ident[8:12], ident[12:16], ident[16:20], ident[20:]))


@lru_cache(maxsize=4096)
def genre_id(name: str) -> str:
    return item_id("Genre", same(name))


class Shelf:
    """One request's view: the tree as it is now and what this person has watched, read once."""

    def __init__(self, service: Any, session: Any) -> None:
        self.service, self.session = service, session
        self.tree = tv_apps_lists.lay(service, session.user.id) if session else service.library.snapshot()
        self.plays: dict[str, Play] = service.store.plays(session.user.id) if session else {}

    def play(self, item: Item) -> Play:
        return self.plays.get(item.saved_as) or Play(item.saved_as)

    def unplayed(self, item: Item) -> tuple[int, int]:
        """(files not watched yet, files in all) under a folder."""
        files = [self.plays.get(f.key) for f in self.tree.files(item)]
        return sum(1 for p in files if p is None or not p.played), len(files)

    def played(self, item: Item) -> bool:
        if not _summed(item):
            return self.play(item).played
        left, total = self.unplayed(item)
        return total > 0 and left == 0

    def user_data(self, item: Item) -> dict:
        play = self.play(item)
        data: dict[str, Any] = {"PlaybackPositionTicks": round(play.position * TICKS), "PlayCount": play.count,
                                "IsFavorite": play.favourite, "Played": play.played,
                                "Key": dashed(item.id), "ItemId": item.id}
        if play.last is not None:
            data["LastPlayedDate"] = iso(play.last)
        if play.position > 0 and item.ticks:
            data["PlayedPercentage"] = min(100.0, play.position * TICKS * 100 / item.ticks)
        if _summed(item):
            left, total = self.unplayed(item)
            data.update(UnplayedItemCount=left, PlayedPercentage=100 * (total - left) / total if total else 0,
                        Played=total > 0 and left == 0)
        return data


def _summed(item: Item) -> bool:
    """Whether it counts as watched when all its films are. The real server does not do this for songs."""
    return item.kind in ("Series", "Season", "BoxSet") or (item.kind == "Playlist" and item.media != "Audio")


def user_data(service: Any, session: Any, item: Item) -> dict:
    return Shelf(service, session).user_data(item)


def item_dto(service: Any, session: Any, item: Item, fields: Collection[str] | None = None) -> dict:
    """One item. ``fields`` None means everything, as the item's own page asks for."""
    return Dto(Shelf(service, session), fields).one(item)


class Dto:
    def __init__(self, shelf: Shelf, fields: Collection[str] | None = (), *, images: bool = True,
                 user: bool = True, deep: bool = False, image_types: Collection[str] = ()) -> None:
        self.shelf, self.service, self.tree = shelf, shelf.service, shelf.tree
        self.fields = None if fields is None else frozenset(f.lower() for f in fields)
        self.deep = deep                         # look into the file itself: one item at a time only
        self.images, self.user = images, user and shelf.session is not None
        self.image_types = frozenset(t.lower() for t in image_types)

    def has(self, name: str) -> bool:
        return self.fields is None or name in self.fields

    def many(self, items: Iterable[Item]) -> list[dict]:
        return [self.one(item) for item in items]

    def one(self, item: Item) -> dict:
        folder = item.kind in FOLDERS
        dto: dict[str, Any] = {
            "Name": item.name, "ServerId": self.service.server_id, "Id": item.id, "ChannelId": None,
            "IsFolder": folder, "Type": item.kind, "LocationType": "FileSystem",
            "MediaType": item.media or "Unknown" if folder else "Audio" if item.kind == "Audio" else "Video"}
        if item.kind in MUSIC:
            self._music(dto, item)
        if item.year:
            dto["ProductionYear"] = item.year
            if item.kind in ("Episode", "Audio", "MusicAlbum"):
                dto["PremiereDate"] = f"{item.year:04d}-01-01T00:00:00.0000000Z"
        if item.index is not None:
            dto["IndexNumber"] = item.index
        if item.index_end is not None:
            dto["IndexNumberEnd"] = item.index_end
        if item.group is not None:
            dto["ParentIndexNumber"] = item.group
        if item.kind in VIEW_KINDS:
            dto["CollectionType"] = _COLLECTION.get(item.id, "playlists")
        if item.kind == "BoxSet":
            dto["DisplayOrder"] = "PremiereDate"
        if item.kind == "Playlist":
            dto["RunTimeTicks"] = item.ticks
        if item.kind == "Series":
            dto["AirDays"] = []
        if item.kind in ("Episode", "Season"):
            self._episode(dto, item)
        if item.key:
            self._file(dto, item)
        if self.user:
            dto["UserData"] = self.shelf.user_data(item)
        self._images(dto, item)
        self._details(dto, item)
        return dto

    # -- by kind -----------------------------------------------------------
    def _music(self, dto: dict, item: Item) -> None:
        dto["RunTimeTicks"] = item.ticks
        if item.kind == "MusicArtist":
            return
        dto["Artists"] = list(item.artists)
        dto["ArtistItems"] = [a for name in item.artists if (a := self._artist(name))]
        if item.album_artist:
            dto["AlbumArtist"] = item.album_artist
        dto["AlbumArtists"] = [a for a in (self._artist(item.album_artist),) if a]
        album = self.tree.items.get(item.album)
        if album:
            dto["Album"], dto["AlbumId"] = album.name, album.id
            cover = pictures.tag(self.service, album) if self.images else ""
            if cover:
                dto["AlbumPrimaryImageTag"] = cover
        if item.kind == "Audio":
            dto["HasLyrics"] = False

    def _artist(self, name: str) -> dict | None:
        found = self.tree.items.get(item_id("MusicArtist", same(name)))
        return {"Name": found.name, "Id": found.id} if found else None

    def _episode(self, dto: dict, item: Item) -> None:
        series = self.tree.items[item.series]
        dto["SeriesName"], dto["SeriesId"] = series.name, series.id
        if item.kind == "Episode":
            season = self.tree.items[item.season]
            dto["SeasonId"], dto["SeasonName"] = season.id, season.name
        if self.has("seriesstudio"):
            dto["SeriesStudio"] = ""

    def _file(self, dto: dict, item: Item) -> None:
        facts = self.service.library.facts(item)
        dto["RunTimeTicks"] = item.ticks
        dto["Container"] = container(facts, item)
        if item.kind != "Audio":
            dto["VideoType"] = "VideoFile"
            if pictures.subtitled(self.service, item):
                dto["HasSubtitles"] = True
            if (facts.get("height") or 0) >= HD and self.has("ishd"):
                dto["IsHD"] = True
            for name in ("Width", "Height"):
                if facts.get(name.lower()) and self.has(name.lower()):
                    dto[name] = facts[name.lower()]
            if self.has("trickplay"):
                dto["Trickplay"] = {}
        if self.has("mediasources") or self.has("mediastreams"):
            media = tv_apps_media.media(self.service, item, deep=self.deep)
            sources = [media.source]
            if self.user and self.deep:         # one item's page: the web app starts with the tracks named here
                sources = [{**media.source, **tv_apps_playback.chosen(self.service, self.shelf.session.user.id, item, media)}]
            if self.has("chapters"):
                dto["Chapters"] = [{"StartPositionTicks": round(c.start * TICKS), "Name": c.title,
                                    "ImageDateModified": NEVER} for c in chapters.parse(media.facts)]
            if self.has("mediasources"):
                dto["MediaSources"] = sources
            if self.has("mediastreams"):
                dto["MediaStreams"] = sources[0]["MediaStreams"]
            if item.kind != "Audio" and any(s.get("Type") == "Subtitle" for s in sources[0]["MediaStreams"]):
                dto["HasSubtitles"] = True

    # -- pictures ------------------------------------------------------------
    def _tag(self, item: Item | None, kind: str) -> str:
        if item is None or (self.image_types and kind.lower() not in self.image_types):
            return ""
        return pictures.tag(self.service, item, kind)

    def _images(self, dto: dict, item: Item) -> None:
        if not self.images:
            return
        dto["ImageTags"] = {kind: tag for kind in pictures.TYPES if kind != "Backdrop" and (tag := self._tag(item, kind))}
        backdrop = self._tag(item, "Backdrop")
        dto["BackdropImageTags"] = [backdrop] if backdrop else []
        dto["ImageBlurHashes"] = {}
        above = self.tree.items.get(item.series or item.album) if item.kind != "MusicAlbum" else None
        if above is not None and above.id != item.id:
            self._parent_images(dto, item, above, backdrop)
        if self.has("primaryimageaspectratio") and (ratio := pictures.aspect(self.service, self._pictured(item))):
            dto["PrimaryImageAspectRatio"] = ratio

    def _pictured(self, item: Item) -> Item:
        """A season without a picture is drawn with its series' poster, so it has that shape."""
        return self.tree.items[item.series] if item.kind == "Season" and not pictures.source(self.service, item) else item

    def _parent_images(self, dto: dict, item: Item, above: Item, own_backdrop: str) -> None:
        poster = self._tag(above, "Primary")
        if poster and item.series:
            dto["SeriesPrimaryImageTag"] = poster
            if item.kind == "Episode":
                dto["ParentPrimaryImageItemId"], dto["ParentPrimaryImageTag"] = above.id, poster
        backdrop, logo, thumb = (self._tag(above, kind) for kind in ("Backdrop", "Logo", "Thumb"))
        if backdrop and not own_backdrop:
            dto["ParentBackdropItemId"], dto["ParentBackdropImageTags"] = above.id, [backdrop]
        if logo:
            dto["ParentLogoItemId"], dto["ParentLogoImageTag"] = above.id, logo
        if thumb:
            dto["ParentThumbItemId"], dto["ParentThumbImageTag"] = above.id, thumb

    # -- everything asked for by name ----------------------------------------
    def _details(self, dto: dict, item: Item) -> None:
        for name, make in _SIMPLE.items():
            if self.has(name.lower()):
                dto[name] = make(item)
        if self.has("chapters"):
            dto.setdefault("Chapters", [])
        if self.has("genres"):
            dto["Genres"] = list(item.genres)
            dto["GenreItems"] = [{"Name": g, "Id": genre_id(g)} for g in item.genres]
        if self.has("settings"):
            dto["LockedFields"], dto["LockData"] = [], False
        if self.has("path"):
            dto["Path"] = shown_path(self.tree, item)
        if self.has("specialfeaturecount"):
            dto["SpecialFeatureCount"] = sum(e.kind != "Trailer" for e in self.tree.extras.get(item.id, ()))
        if self.has("localtrailercount"):
            dto["LocalTrailerCount"] = sum(e.kind == "Trailer" for e in self.tree.extras.get(item.id, ()))
        if item.kind == "Movie" and self.has("productionlocations"):
            dto["ProductionLocations"] = []
        if item.kind in FOLDERS:
            self._folder(dto, item)

    def _folder(self, dto: dict, item: Item) -> None:
        children = self.tree.children.get(item.id, ())
        if self.has("childcount") or item.kind == "Playlist" or (
                item.kind != "Series" and self.has("recursiveitemcount")):
            dto["ChildCount"] = len(children)
        if self.has("recursiveitemcount") and item.kind not in VIEW_KINDS and item.kind != "UserRootFolder":
            dto["RecursiveItemCount"] = sum(1 for _ in self.tree.files(item))
        if self.has("datelastmediaadded"):
            dto["DateLastMediaAdded"] = iso(item.added)
        if item.kind in ("MusicArtist", "MusicAlbum", "Playlist") and self.has("cumulativeruntimeticks"):
            dto["CumulativeRunTimeTicks"] = item.ticks
        if item.kind == "MusicArtist" and self.has("itemcounts"):
            dto.update(counts(self.tree.below(item)))


def counts(items: Iterable[Item]) -> dict[str, int]:
    found = {f"{name}Count": 0 for name in _COUNTED}
    for item in items:
        name = f"{_COUNT_KIND.get(item.kind, item.kind)}Count"
        if name in found:
            found[name] += 1
    return found


def container(facts: dict, item: Item) -> str:
    name = facts.get("format_name") or ""
    suffix = item.row["rel_path"].rpartition(".")[2].lower() if item.row else ""
    return ("webm" if suffix == "webm" else "mkv") if name.startswith("matroska") else name or suffix


def shown_path(tree: Snapshot, item: Item) -> str:
    """Where the file is inside the shared folder. The host's own directories are not the apps' business."""
    if item.row is None and not item.where[0]:
        return f"/{item.name}"
    label = tree.label(item.where[0])
    inside = item.row["rel_path"] if item.row else item.where[1]
    return "/" + "/".join(part for part in (label, inside) if part)


def by_name(service: Any, kind: str, name: str) -> dict:
    """A genre, studio or year: an item that is only a name."""
    ident = item_id(kind, name) if kind == "Year" else genre_id(name)
    return {"Name": name, "ServerId": service.server_id, "Id": ident, "ChannelId": None, "Type": kind,
            "SortName": sort_name(name),
            "ImageTags": {}, "BackdropImageTags": [], "ImageBlurHashes": {}, "LocationType": "FileSystem",
            "MediaType": "Unknown",
            "UserData": {"PlaybackPositionTicks": 0, "PlayCount": 0, "IsFavorite": False, "Played": False,
                         "Key": f"{kind}-{name}", "ItemId": ident}}


MUSIC = frozenset(("Audio", "MusicAlbum", "MusicArtist"))
_SIMPLE: dict[str, Any] = {
    "CanDelete": lambda _i: False,
    "CanDownload": lambda i: bool(i.key),
    "DateCreated": lambda i: iso(i.added),
    "DisplayPreferencesId": lambda i: i.id if i.kind in VIEW_KINDS or i.kind == "UserRootFolder"
    else item_id("DisplayPreferences", i.kind),
    "EnableMediaSourceDisplay": lambda _i: True,
    "Etag": lambda i: item_id("etag", f"{i.id}{i.name}{i.added}"),
    "ExternalUrls": lambda _i: [],
    "ParentId": lambda i: None if i.id == ROOT_ID or i.kind == "UserView" else i.parent,
    "People": lambda _i: [],
    "PlayAccess": lambda _i: "Full",
    "ProviderIds": lambda _i: {},
    "RemoteTrailers": lambda _i: [],
    "SortName": lambda i: i.sort,
    "Studios": lambda _i: [],
    "Taglines": lambda _i: [],
    "Tags": lambda _i: [],
}
