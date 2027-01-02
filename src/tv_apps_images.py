"""Pictures for TV apps: posters, backdrops and logos, found on the host's own disk.

In order: artwork beside the film, the picture inside the file, artwork SmoothCast already fetched
for this title (never fetched from here), then a frame of the film. Made pictures are kept in one
size-capped cache. Many apps fetch pictures without their sign-in, so nothing here reaches the network
and at most two FFmpeg runs happen at once. Ids of shows are guessable from their names, so in a house
with a PIN a stranger's request must carry the picture's own tag, which only a signed-in app was told.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import stat
import subprocess
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import art_source
import cache_privacy
import media_tools
import paths
import screenshot
import store
import task_runtime
import tv_apps_lists
from tv_apps_http import HttpError, Request, Response, Router
from tv_apps_library import FOLDERS, LISTS, VIEW_KINDS, Item, clean_id

MAX_FILE = 20 * 1024 * 1024
CACHE_BYTES = 256 * 1024 * 1024
CACHE_FILES = 6000
SURVEY_WAIT = 1.0                               # seconds a request waits for the walk below
LOOK_SECONDS = 600.0                            # how long a folder's listing and a failure are believed
FFMPEG_SECONDS = 20
MIMES = {"jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}
_EXTS = (".jpg", ".jpeg", ".png", ".webp")
_SUBTITLES = (".srt", ".ass", ".ssa", ".vtt", ".sub", ".sup")
# Generic names beside the item, then the endings used after the film's own file name.
_BESIDE = {
    "Primary": (("poster", "folder", "cover", "movie", "default"), ("-poster", "")),
    "Backdrop": (("fanart", "backdrop", "background"), ("-fanart", "-backdrop")),
    "Thumb": (("landscape", "thumb"), ("-landscape", "-thumb")),
    "Logo": (("clearlogo", "logo"), ("-clearlogo", "-logo")),
    "Banner": (("banner",), ("-banner",)),
    "Art": (("clearart",), ("-clearart",)),
    "Disc": (("disc", "discart"), ("-disc",)),
}
_ALBUM = ("folder", "cover", "front", "album", "poster", "artist")
TYPES = tuple(_BESIDE)


class Source(NamedTuple):
    kind: str                                   # "file", "embedded" or "frame"
    path: Path
    stamp: str                                  # changes when the picture would
    detail: float = 0.0                         # stream number, or seconds into the film

    @property
    def tag(self) -> str:
        return hashlib.sha256(f"{self.kind}\0{self.stamp}".encode("utf-8", "surrogatepass")).hexdigest()[:32]


class _Remembered:
    """A small thread-safe memory whose entries expire."""

    def __init__(self, limit: int) -> None:
        self._limit, self._lock = limit, threading.Lock()
        self._kept: OrderedDict[Any, tuple[float, Any]] = OrderedDict()

    def get(self, key: Any, make: Callable[[], Any]) -> Any:
        with self._lock:
            found = self._kept.get(key)
        if found and time.monotonic() - found[0] < LOOK_SECONDS:
            return found[1]
        value = make()
        self.put(key, value)
        return value

    def holds(self, key: Any) -> bool:
        with self._lock:
            found = self._kept.get(key)
        return found is not None and time.monotonic() - found[0] < LOOK_SECONDS

    def put(self, key: Any, value: Any) -> None:
        with self._lock:
            self._kept[key] = (time.monotonic(), value)
            self._kept.move_to_end(key)
            while len(self._kept) > self._limit:
                self._kept.popitem(last=False)


_SUBTITLE = Source("subtitle", Path(), "")
_folders = _Remembered(4096)
_failed = _Remembered(4096)                     # source tags that gave no picture
_ffmpeg = threading.BoundedSemaphore(2)
_cache_lock = threading.Lock()
_cache_used: dict[Path, list[int]] = {}         # cache directory -> [files, bytes]


# -- finding ---------------------------------------------------------------
def source(service: Any, item: Item, kind: str = "Primary") -> Source | None:
    """Where the picture comes from, decided without decoding anything; None when there is none."""
    if kind not in _BESIDE:
        return None
    found = _beside(service, item, kind) or (_inside(service, item) if kind == "Primary" else None)
    if found is None and kind == "Primary" and item.kind in FOLDERS:
        found = _borrowed(service, item)
    return None if found is None or _failed.holds(found.tag) else found


def _source(service: Any, kind: str, path: Path, stamp: object, detail: float = 0.0) -> Source:
    """Content keys and artwork names can be worked out from a film or its title, so every tag also
    holds a secret of this server: knowing a tag then means having been told it."""
    return Source(kind, path, f"{_secret(service)}\0{stamp}", detail)


def _secret(service: Any) -> str:
    return _folders.get(("secret", service.server_id),
                        lambda: service.store.meta("picture_secret", lambda: secrets.token_hex(16)))


def tag(service: Any, item: Item, kind: str = "Primary") -> str:
    found = source(service, item, kind)
    return _told(service, item, found) if found else ""


def _told(service: Any, item: Item, found: Source) -> str:
    """The tag apps are given. A list shows a film's picture under a tag of its own: whoever was told the
    film's must not find out with it whose list the film is in."""
    if not item.covers:
        return found.tag
    return hashlib.sha256(f"{_secret(service)}\0{item.id}\0{found.tag}".encode()).hexdigest()[:32]


def aspect(service: Any, item: Item) -> float | None:
    """Width over height of the main picture, so apps can lay out a grid before loading it."""
    found = source(service, item)
    if found is None:
        return None
    if found.kind == "file":
        size = _measure(found.path)
        return size[0] / size[1] if size else None
    row = item.row or {}
    if found.kind == "frame" and row.get("width") and row.get("height"):
        return row["width"] / row["height"]
    if found.kind == "embedded" and row:
        streams = service.library.facts(item).get("streams") or ()
        art: dict = next((s for s in streams if s.get("index") == found.detail), {})
        if art.get("width") and art.get("height"):
            return art["width"] / art["height"]
    return 1.0 if item.kind in ("Audio", "MusicAlbum", "MusicArtist") or item.media == "Audio" else 16 / 9


def _borrowed(service: Any, item: Item) -> Source | None:
    """A series, album, list or view with no picture of its own shows one from inside it."""
    tree = service.library.snapshot()
    if item.kind == "Season":
        series = tree.items.get(item.series)
        if series and _beside(service, series, "Primary"):
            return None                          # apps already fall back to the series poster
    children = [tree.items[one] for one in item.covers if one in tree.items] or tree.children.get(item.id, ())
    return next((found for child in children[:3] if (found := source(service, child))), None)


def _beside(service: Any, item: Item, kind: str) -> Source | None:
    if item.kind == "UserRootFolder" or item.kind in VIEW_KINDS or item.kind in LISTS:
        return None                              # no directory of their own
    tree = service.library.snapshot()
    names, endings = _BESIDE[kind]
    if item.kind in ("MusicAlbum", "MusicArtist") and kind == "Primary":
        names = _ALBUM
    listing = _listing(service, tree, item, item.where)
    wanted: list[str] = []
    if item.key:
        stem = item.row["rel_path"].rpartition("/")[2].rpartition(".")[0].lower() if item.row else ""
        if item.kind == "Episode" and kind == "Primary":
            endings = ("-thumb", "")
        elif item.kind == "Episode" and kind == "Thumb":
            endings = ()
        wanted = [stem + ending for ending in endings]
        if item.kind == "Movie" and tree.alone(item):
            wanted += names                      # in a folder of many films poster.jpg belongs to none of them
    elif item.kind == "Season":
        series = tree.items.get(item.series)
        if series and series.where != item.where:
            wanted = list(names)
        else:
            listing = _listing(service, tree, item, series.where if series else item.where)
        above = _listing(service, tree, item, series.where) if series else {}
        prefix = f"season{item.index:02d}-" if item.index else "season-specials-"
        numbered = _pick(above, [prefix + name for name in names])
        if numbered:
            return numbered
    elif item.where[1] or item.kind == "Series":
        wanted = list(names)
    return _pick(listing, wanted)


def subtitle_beside(service: Any, item: Item) -> bool:
    if item.row is None:
        return False
    stem = item.row["rel_path"].rpartition("/")[2].rpartition(".")[0].lower()
    return "\0" + stem in _listing(service, service.library.snapshot(), item, item.where)


def subtitled(service: Any, item: Item) -> bool:
    if not item.key or item.kind == "Audio":
        return False
    streams = service.library.facts(item).get("streams") or ()
    return any(s.get("codec_type") == "subtitle" for s in streams) or subtitle_beside(service, item)


class _Survey:
    """Which items have which picture or subtitles, for filters. Only the disk knows, folder by folder,
    so one walk per tree runs beside the requests; until it ends they answer with what it has found."""

    def __init__(self) -> None:
        self.found: dict[str, list[str]] = {kind: [] for kind in (*TYPES, "Subtitles")}
        self.done = threading.Event()

    def walk(self, service: Any, tree: Any, scope: task_runtime.Scope) -> None:
        try:
            for item in tree.listed:
                scope.check()
                for kind in TYPES:
                    if source(service, item, kind):
                        self.found[kind].append(item.id)
                if subtitled(service, item):
                    self.found["Subtitles"].append(item.id)
        finally:
            self.done.set()


def having(service: Any, kind: str) -> frozenset[str]:
    """Ids of the items with a picture of this kind, or with "Subtitles"."""
    tree = service.library.snapshot()
    mine = _Survey()
    survey = tree.notes.setdefault(("survey",), mine)
    if survey is mine:
        runtime = task_runtime.shared()
        if runtime.spawn_daemon("tv-apps-survey", runtime.scope(), lambda scope: mine.walk(service, tree, scope),
                                thread_name="sc-tv-apps-survey") is None:
            mine.done.set()
    survey.done.wait(SURVEY_WAIT)
    return frozenset(survey.found.get(kind, ()))


def _pick(listing: dict[str, Source], names: list[str]) -> Source | None:
    return next((listing[name + ext] for name in names for ext in _EXTS if name + ext in listing), None)


def _listing(service: Any, tree: Any, item: Item, where: tuple[str, str]) -> dict[str, Source]:
    """Image and subtitle files in one library directory, by lower-case name."""
    return _folders.get((service.server_id, where), lambda: _look(service, tree, item, where))


def _look(service: Any, tree: Any, item: Item, where: tuple[str, str]) -> dict[str, Source]:
    inside = next((f for f in tree.files(item) if f.where[0] == where[0]
                   and (f"{f.where[1]}/".startswith(f"{where[1]}/") or not where[1])), None)
    path = service.library.path(inside) if inside else None
    if inside is None or path is None:
        return {}
    down = inside.where[1][len(where[1]):].strip("/")
    folder = path.parents[len(down.split("/")) if down else 0]
    found: dict[str, Source] = {}
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                name = entry.name.lower()
                if name.endswith(_SUBTITLES):    # filed under every film name it could belong to
                    words = name.split(".")
                    found.update(("\0" + ".".join(words[:n]), _SUBTITLE) for n in range(1, len(words)))
                elif name.endswith(_EXTS) and entry.is_file(follow_symlinks=False):
                    info = entry.stat(follow_symlinks=False)
                    if 0 < info.st_size <= MAX_FILE:
                        found[name] = _source(service, "file", Path(entry.path),
                                              f"{entry.path}\0{info.st_mtime_ns}\0{info.st_size}")
    except OSError:
        return {}
    return found


def _inside(service: Any, item: Item) -> Source | None:
    """Embedded picture, artwork already fetched for this title, or a moment of the film."""
    row = item.row
    if row is None:
        return None
    path = service.library.path(item)
    if path is None:
        return None
    facts = service.library.facts(item)
    embedded = art_source.embedded_art_index(facts)
    if embedded is not None:
        return _source(service, "embedded", path, item.key, embedded)
    if item.kind == "Audio":
        return None
    fetched = _fetched(service, path.name)
    if fetched:
        return fetched
    if row.get("height") or art_source.motion_video_index(facts) is not None:
        return _source(service, "frame", path, item.key, art_source.frame_position(row.get("duration")))
    return None


def _fetched(service: Any, name: str) -> Source | None:
    """Catalogue artwork the room looked up earlier for this exact film or episode."""
    root = paths.cache_dir() / "catalogue-art"
    kept = _folders.get(root, lambda: _cached_names(root))
    if not kept:
        return None
    from external_identity import external_title_query
    query = external_title_query({"title": name})
    if not query or query[0] not in ("film", "episode"):
        return None
    file = hashlib.sha256(repr((1, query)).encode()).hexdigest() + ".art"
    if file not in kept:
        return None
    try:
        return _source(service, "file", root / file, f"{file}\0{(root / file).lstat().st_mtime_ns}")
    except OSError:
        return None


def _cached_names(root: Path) -> frozenset[str]:
    try:
        return frozenset() if root.is_symlink() else frozenset(os.listdir(root))
    except OSError:
        return frozenset()


# -- making ----------------------------------------------------------------
def picture(found: Source, box: Box) -> tuple[Path, str]:
    """A file holding the picture at the size asked for, and its type. HttpError 404 when it cannot be read."""
    base = found.path if found.kind == "file" else _cached(
        f"{found.tag}\0whole", lambda: _extract(found)) or _missing(found)
    kind, size = _sniff(base) or _missing(found), _measure(base)
    target = box.fit(*size) if size else None
    if target is None or target == size:
        return base, MIMES[kind]
    out = "png" if kind == "png" else "jpeg"
    made = _cached(f"{found.tag}\0{target}\0{out}", lambda: _run(
        ["-protocol_whitelist", "file", "-i", str(base), "-frames:v", "1", "-vf",
         f"scale={target[0]}:{target[1]}:flags=bicubic", *_output(out)]))
    return (made, MIMES[out]) if made else (base, MIMES[kind])


def _missing(found: Source) -> Any:
    _failed.put(found.tag, True)
    raise HttpError(404, "There is no such image")


def _extract(found: Source) -> bytes | None:
    here = ["-protocol_whitelist", "file,pipe", "-i", str(found.path)]
    if found.kind == "embedded":
        return _run([*here, "-map", f"0:{int(found.detail)}", "-frames:v", "1", "-c", "copy", "-f", "image2pipe", "-"])
    # Of a second or so of film, the most typical frame: seldom a fade or a black gap.
    frame = _run(["-ss", f"{found.detail:.3f}", *here, "-map", "0:V:0", "-an", "-sn", "-dn", "-frames:v", "1",
                  "-vf", "thumbnail=24,scale=trunc(iw*sar/2)*2:ih,setsar=1,scale='min(1280,iw)':-2", *_output("jpeg")])
    if frame:
        return frame
    try:
        return screenshot.poster_frame(found.path)
    except screenshot.CaptureError:
        return None


def _output(kind: str) -> list[str]:
    codec = ["-c:v", "png"] if kind == "png" else ["-c:v", "mjpeg", "-q:v", "3"]
    return [*codec, "-f", "image2pipe", "-"]


def _run(args: list[str]) -> bytes | None:
    command = screenshot._niced([media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel",
                                 "error", "-threads", "1", "-filter_threads", "1", *args], 5)
    if not _ffmpeg.acquire(timeout=FFMPEG_SECONDS):
        raise HttpError(503, "Busy making other pictures")
    try:
        done = subprocess.run(command, capture_output=True, timeout=FFMPEG_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    finally:
        _ffmpeg.release()
    return done.stdout if done.returncode == 0 and 0 < len(done.stdout) <= MAX_FILE else None


# -- the cache on disk -----------------------------------------------------
def _cached(key: str, make: Callable[[], bytes | None]) -> Path | None:
    root = paths.cache_dir() / "tv-apps-art"
    path = root / (hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest() + ".img")
    if path.is_file():
        return path
    data = make()
    if not data:
        return None
    with _cache_lock:
        try:
            cache_privacy.ensure_private_directory(root)
            store.replace_bytes(path, data, durable=False)
            _trim(root, len(data))
        except OSError:
            return None
    return path


def _trim(root: Path, added: int) -> None:
    """Forget the oldest pictures once over the cap; down to three quarters, so it is rarely needed."""
    used = _cache_used.get(root)
    if used is not None:
        used[0] += 1
        used[1] += added
        if used[0] <= CACHE_FILES and used[1] <= CACHE_BYTES:
            return
    kept = sorted((info.st_mtime_ns, info.st_size, path) for path in root.glob("*.img")
                  if stat.S_ISREG((info := path.lstat()).st_mode))
    files, size = len(kept), sum(entry[1] for entry in kept)
    if files > CACHE_FILES or size > CACHE_BYTES:
        for _at, bytes_, path in kept:
            if files <= CACHE_FILES * 3 // 4 and size <= CACHE_BYTES * 3 // 4:
                break
            path.unlink(missing_ok=True)
            files, size = files - 1, size - bytes_
    _cache_used[root] = [files, size]


# -- sizes -----------------------------------------------------------------
class Box(NamedTuple):
    """The size an app asked for; 0 where it did not say."""
    width: int = 0
    height: int = 0
    max_width: int = 0
    max_height: int = 0
    fill_width: int = 0
    fill_height: int = 0

    def fit(self, width: int, height: int) -> tuple[int, int]:
        """The size to send: never larger than the picture, its shape kept unless both sides are fixed."""
        if self.width and self.height:
            return min(self.width, width), min(self.height, height)
        wide, high = self.width or self.max_width, self.height or self.max_height
        limits = [wanted / have for wanted, have in ((wide, width), (high, height)) if wanted]
        fill = [wanted / have for wanted, have in ((self.fill_width, width), (self.fill_height, height)) if wanted]
        scale = min([1.0, *limits, *([max(fill)] if fill else [])])
        return max(1, round(width * scale)), max(1, round(height * scale))


def _head(path: Path) -> bytes:
    try:
        with path.open("rb") as file:
            return file.read(256 * 1024)
    except OSError:
        return b""


def _kind(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    return "webp" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else ""


def _sniff(path: Path) -> str:
    return _kind(_head(path))


def _measure(path: Path) -> tuple[int, int] | None:
    return _folders.get(("size", path), lambda: _dimensions(_head(path)))


def _dimensions(data: bytes) -> tuple[int, int] | None:
    kind, size = _kind(data), (0, 0)
    if kind == "png" and len(data) >= 24:
        size = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    elif kind == "webp" and len(data) >= 30:
        if data[12:16] == b"VP8X":
            size = 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
        elif data[12:16] == b"VP8L":
            bits = int.from_bytes(data[21:25], "little")
            size = 1 + (bits & 0x3FFF), 1 + (bits >> 14 & 0x3FFF)
        else:
            size = (int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(data[28:30], "little") & 0x3FFF)
    elif kind == "jpeg":
        at = 2
        while at + 9 < len(data) and data[at] == 0xFF:
            mark, length = data[at + 1], int.from_bytes(data[at + 2:at + 4], "big")
            if 0xC0 <= mark <= 0xCF and mark not in (0xC4, 0xC8, 0xCC):
                size = int.from_bytes(data[at + 7:at + 9], "big"), int.from_bytes(data[at + 5:at + 7], "big")
                break
            at += 2 + length
    return size if all(0 < side <= 32768 for side in size) else None


# -- routes ----------------------------------------------------------------
def register(router: Router) -> None:
    for template in ("/Items/{id}/Images/{type}", "/Items/{id}/Images/{type}/{index}"):
        router.add("GET", template, image, auth=False)
    router.add("GET", "/Items/{id}/Images", images)


def _kind_asked(request: Request) -> str:
    asked = request.args["type"].lower()
    return next((kind for kind in TYPES if kind.lower() == asked), "")


def _shown(service: Any, request: Request) -> Item | None:
    """The item a picture is asked for: in the library, or a list this person has. Without a sign-in it
    may be anybody's list, which only its own tag then opens."""
    ident = clean_id(request.args["id"])
    if (item := service.library.item(ident)) is not None:
        return item
    return tv_apps_lists.lay(service, request.session.user.id if request.session else None).items.get(ident)


def image(service: Any, request: Request) -> Response:
    item = _shown(service, request)
    first = clean_id(request.args.get("index", "0")) in ("0", "")
    found = source(service, item, _kind_asked(request)) if item and first else None
    if item is None or found is None or not (
            request.q("tag") == _told(service, item, found) or _open(service, request, item)):
        raise HttpError(404, "There is no such image")      # the same answer, so it does not tell which
    asked = [max(0, min(request.q_int(name) or 0, 8192)) for name in
             ("width", "height", "maxWidth", "maxHeight", "fillWidth", "fillHeight")]
    etag = '"' + hashlib.sha256(f"{found.tag}{asked}".encode()).hexdigest()[:32] + '"'
    headers = {"ETag": etag, "Cache-Control": "public, max-age=31536000" if request.q("tag") else "public"}
    if request.headers.get("if-none-match") == etag:
        return Response(304, headers=headers)
    path, mime = picture(found, Box(*asked))
    return Response(content_type=mime, headers=headers, file=path)


def _open(service: Any, request: Request, item: Item) -> bool:
    """Whether the picture may go out without its tag. Of one person's list, only to that person."""
    if item.kind in ("Playlist", "UserView"):
        return request.session is not None
    return service.auth.trusted_place(request)


def images(service: Any, request: Request) -> Response:
    from tv_apps_http import reply
    item = _shown(service, request)
    if item is None:
        raise HttpError(404)
    found = []
    for kind in TYPES:
        one = source(service, item, kind)
        if one:
            size = _measure(one.path) if one.kind == "file" else None
            found.append({"ImageType": kind, "ImageTag": _told(service, item, one), **({"ImageIndex": 0} if kind == "Backdrop" else {}),
                          **({"Width": size[0], "Height": size[1]} if size else {})})
    return reply(found)
