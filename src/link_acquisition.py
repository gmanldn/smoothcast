"""Bounded, host-authorised acquisition of single-video and BitTorrent links.

The guest supplies a canonical media identity, never a command, tracker,
webseed, path or credentials. External tools run only through an explicitly
configured host sandbox launcher. This is the room-host executor; remote
mesh scheduling and persistent cross-node job leases are separate concerns.
"""
from __future__ import annotations

import base64
from collections import OrderedDict
from concurrent.futures import wait
from contextlib import contextmanager
from dataclasses import dataclass, field
import error_log
import find_query
import find_schema
import find_classify
import find_seasons
import frozen_runtime
import guest_messages
import youtube_captions
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import unicodedata
import time
from urllib.parse import parse_qs, urlencode, urlsplit
from typing import Callable
import link_tools
import media_probe_runner
import media_tools
import find_extras
import indexers
import magnet_sources
import stremio_addons
from torrent_arrival import ArrivingFile
import torrent_bandwidth
import torrent_frontier
import mp4_index
import bencode_lite
import magnet_cache
import owner_trackers
import tracker_book
import tracker_probe
import task_runtime
import update_admission

MAX_LINK = 1500
# Free disk space is the only size limit (owner, 26 December 2026). MAX_BYTES just rejects absurd
# numbers; the Linux sandbox launchers hold the same per-file bound.
MAX_BYTES = 1 << 40
# With looks 0.25 s apart, a tool that only wrote got up to 1,056,964,608 bytes too far on hosted Windows
# (#10727) and 919,601,152 in the Linux packages (#10858). So keep more than that free, and look more often.
FREE_RESERVE = 1536 * 1024**2    # a running download stops here
START_RESERVE = 3 * 1024**3      # left over on top of the file before a download may start
LOOK_SECONDS = 0.05              # between two looks at the disk
MAX_FILES = 128
MAX_PENDING = 4
MAX_RECORDS = 24
MAX_CACHE_DIRECTORIES = 128
MAX_SECONDS = 1800
SIZED_BYTES = 2 * 1024**3        # a file up to this size gets MAX_SECONDS; larger ones pro rata
MAX_JOB_SECONDS = 12 * 3600      # one lane serves the room, so even a huge file ends eventually
MEDIA_SUFFIXES = frozenset({
    ".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".ts",
    ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wav",
})
RATE_WINDOW_SECONDS = 1.0  # throughput sample window
RATE_SMOOTHING = 0.5      # weight of the newest window in the smoothed MB/s
TERMINAL = frozenset({"ready", "failed", "cancelled", "delivery_uncertain"})
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}\Z")
REQUEST_ID = re.compile(r"[A-Za-z0-9_.-]{1,80}\Z")
SEARCH_LIMIT = 10
SEARCH_MAX_ROWS = 600  # safety bound on "More results"; YouTube usually runs out first
SEARCH_MAX_OFFSET = SEARCH_MAX_ROWS - SEARCH_LIMIT
SEARCH_ROW_BYTES = 4096  # output allowance per ranked row; flat rows are about 2 KiB
SEARCH_SURPLUS = 20  # extra ranked rows walked so filtered ones do not shorten a page (#9510)
SEARCH_WALK_TTL = 900.0  # a new first page after this asks YouTube again
SEARCH_WALKS = 8  # queries whose paging stays stable
SEARCH_OUTPUT_LIMIT = 512 * 1024
EXACT_OUTPUT_LIMIT = 4 * 1024 * 1024  # one full record lists ~160 caption tracks (#9530)
SEARCH_SECONDS = 20
SEARCH_SETTLE_SECONDS = 0.5
_SEARCH_SLOT = threading.BoundedSemaphore(1)
# Distinct discovery sources must not starve each other; still one in-flight
# request per source across all rooms, with existing time/output bounds.
_MAGNET_SEARCH_SLOT = threading.BoundedSemaphore(1)


def search_seconds(depth: int) -> int:
    """A deeper YouTube walk fetches more continuation pages, so it gets longer."""
    return SEARCH_SECONDS + max(0, depth - 100) // 10


def page_seconds(offset: int) -> int:
    """Longest walk a page may need, for callers that wait on another host."""
    return search_seconds(SEARCH_MAX_ROWS if offset else 0)


def _take_search_slot() -> None:
    if not _MAGNET_SEARCH_SLOT.acquire(blocking=False):
        raise LinkError(429, "Magnet search is busy. Try again shortly.")


def _release_search_slot() -> None:
    _MAGNET_SEARCH_SLOT.release()


_MAGNET_CACHE = magnet_cache.Cache()
NO_STREAM_ADDON = ("No addon that lists torrents is installed. No reviewed built-in title matches this query. "
                   "The host can add one, or connect Prowlarr, in Settings under Torrent sources and trackers.")
NO_SOURCE_ON = ("No addon that lists torrents is installed, and reviewed open films are switched off. "
                "The host can change both in Settings under Torrent sources and trackers.")

# Reviewed open-film metadata from https://webtorrent.io/free-torrents.
# Neither the search term nor an addon response can change these origins or hashes.
_WEBTORRENT_FILMS = (
    ("Big Buck Bunny", "big-buck-bunny", "dd8255ecdc7ca55fb0bbf81323d87062db1f6d1c"),
    ("Cosmos Laundromat", "cosmos-laundromat", "c9e15763f722f23e98a29decdfae341b98d53056"),
    ("Sintel", "sintel", "08ada5a7a6183aae1e09d831df6748d566095a10"),
    ("Tears of Steel", "tears-of-steel", "209c8226b299b308beaf2b9cd3fb49212dbd13ec"),
)


def _publisher_matches(text):
    """Reviewed films a search names: some of the title's words, or all of it with a year, an article or a typo."""
    name, year = find_query.split_year(text)
    terms = re.findall(r"[^\W_]+", name.casefold())
    if not year and len(terms) > 1 and re.fullmatch(r"(?:19|20)\d\d", terms[-1]):
        year = terms.pop()
    if len(terms) > 1 and terms[0] in ("a", "an", "the"):
        del terms[0]
    if not set(terms) - find_query._FILLER:
        return ()
    return tuple(entry for entry in _WEBTORRENT_FILMS
                 if not year and set(terms) <= set(re.findall(r"[^\W_]+", entry[0].casefold()))
                 or find_query.title_identity_rank(" ".join(terms), entry[0]))

# Live length resolution has its own bounded capacity; guest discovery cannot
# starve the current playback metadata. All existing isolation gates still apply.
_DURATION_SLOT = threading.BoundedSemaphore(1)
# Title metadata must not queue behind slow exact-video subprocesses. Two
# title slots let a new observation overtake one superseded request.
_TITLE_DURATION_SLOT = threading.BoundedSemaphore(2)


class LinkError(ValueError):
    def __init__(self, status: int, message: str, *, magnet_coverage: dict[str, str] | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.magnet_coverage = magnet_coverage
        self.addon_attempts: dict[str, int] | None = None
        self.indexer_report: dict[str, int] | None = None


class OversizedResponse(LinkError):
    """The answer is over our own byte limit: ask for less; the source is not down."""

    def __init__(self, message: str):
        super().__init__(502, message)


class MagnetSearchResults(list):
    """Magnet rows, and whether every applicable source gave an answer."""
    complete: bool = True
    reason: str = ""   # why nothing fresh came at all; empty when only some addons failed
    coverage: dict[str, str] | None = None
    addon_attempts: dict[str, int] | None = None   # requests made by this search; shown to the host only
    indexer_report: dict[str, int] | None = None   # the same for the host's torrent sites (#10479)


def _magnet_coverage(have_addons: bool, have_publisher: bool, state: str = "not_searched",
                     *, publisher_on: bool = True, have_indexers: bool = False) -> dict[str, str]:
    """Fixed public family names only; no addon addresses, keys or history."""
    return {"webtorrent": "switched_off" if not publisher_on else state if have_publisher else "not_applicable",
            "addons": state if have_addons else "not_configured",
            **({"indexers": state} if have_indexers else {})}   # named only when the host connected one (#10479)


def _silent_sources(publisher: bool, coverage: dict[str, str]) -> str:
    """Why a search came back with nothing at all."""
    if publisher:
        return "Reviewed media sources did not answer. Try again shortly."
    asked = [name for name in ("addons", "indexers") if coverage.get(name) not in (None, "not_configured")]
    if coverage.get("indexers") == "resting" and coverage["addons"] != "incomplete":
        return "Your indexers are resting after a fault. Try again in a few minutes."
    if len(asked) == 2 and "incomplete" in (coverage["addons"], coverage["indexers"]):
        return "Some of your addons and indexers did not answer. Try again shortly."
    name = next((n for n in asked if coverage[n] in ("partial", "incomplete")), "addons")
    return (f"Some of your {name} did not answer. Try again shortly." if coverage[name] == "partial"
            else f"Your {name} did not answer. Try again shortly.")


def _source_coverage(rows: list, complete: bool) -> str:
    return "searched" if complete else "partial" if rows else "incomplete"


def season_groups(results: list[dict]) -> list[dict]:
    """Additive season coordinates, preserving distinct releases and old pointers.

    A filename's season marker is not proof of work identity. Only fresh,
    measured seed counts may rank a release above its alternatives.
    """
    rows = []
    seen = set()
    now = time.time()
    for r in results:
        if not isinstance(r, dict) or r.get("kind") != "show":
            continue
        identity = r.get("id")
        if (not isinstance(identity, str)
                or find_schema.canonical_infohash(identity) != identity or identity in seen):
            continue
        seen.add(identity)
        seeds, observed, _ = find_schema.seed_observation(
            r.get("seeders"), r.get("seeders_observed_at"), r.get("seed_provenance"))
        if observed is None or not 0 <= now - observed <= find_schema.FRESH_SECONDS:
            seeds = None
        rows.append({"name": str(r.get("title") or ""), "seeds": seeds, "id": identity})
    groups = find_seasons.group_results(rows)
    if not any(g.label != find_seasons.OTHER for g in groups):
        return []
    return [{"label": g.label, "season": g.season,
             "pack": g.pack["id"] if g.pack else None,
             "pack_variants": [row["id"] for row in g.pack_variants],
             "episodes": [{"episode": n, "id": row["id"],
                           "variants": [v["id"] for v in g.episode_variants[n]]}
                          for n, row in g.episodes],
             "other": [row["id"] for row in g.others]}
            for g in groups]


def magnet_search_response(results: list[dict], query: object = None, kind: object = None,
                           lookup=None) -> dict:
    payload = {"results": results}
    if isinstance(query, str):
        # An addon says which work it listed a release for, and a reviewed film is known by its hash.
        # Neither proves what a file holds, so each is a possible match at most (#10463).
        films = {entry[2] for entry in _publisher_matches(query)}
        payload["title_matches"] = {
            row["id"]: max(
                find_query.title_identity_rank(query, row.get("title")),
                int(row["id"] in films),
                min(1, find_query.title_identity_rank(query, row.get("work") if row.get("addon") is True else None)),
                int(row.get("kind") == "show"
                    and find_seasons.possible_series_release(query, row.get("title"))))
            for row in results if isinstance(row, dict) and isinstance(row.get("id"), str)
        }
    if query is not None or kind is not None:
        coverage: dict = {}
        classification, work, works = find_classify.classify_with_works(query, lookup, kind, coverage=coverage)
        if coverage:
            payload["metadata_coverage"] = coverage
        if works:
            payload["works"] = works
        payload["classification"] = classification
        if work is not None:
            payload["work"] = work
    seasons = season_groups(results)
    if seasons:
        payload["seasons"] = seasons
    guide = stremio_addons.guide_for(query) if isinstance(query, str) else None
    if guide:
        payload["episode_guide"] = guide
    if (isinstance(query, str) and stremio_addons.episode(query) is None
            and (guide and (getattr(results, "coverage", None) or {}).get("addons") == "no_torrents"
                 or any(row.get("addon") is True and row.get("kind") == "show" for row in results))):
        payload["episode_assumed"] = True   # addons list torrents by episode: they were asked for S01E01 (#10604)
    if source_coverage := getattr(results, "coverage", None):
        payload["magnet_coverage"] = dict(source_coverage)
    if getattr(results, "complete", True) is False:
        payload["incomplete"] = True
        if reason := getattr(results, "reason", ""):
            payload["discovery_error"] = reason
    return payload


def magnet_discovery_response(search, query, kind, lookup, cancelled, *, host=False):
    """An addon outage must not hide independently identified work metadata.

    Only a *host* reply carries the addon and indexer request counts (#10463, #10479).
    """
    def counted(payload, found):
        for name in ("addon_attempts", "indexer_report") if host else ():
            if counts := getattr(found, name, None):
                payload[name] = dict(counts)
        return payload

    if cancelled():
        raise LinkError(403, guest_messages.ACCESS_REMOVED)
    try:
        results = search()
    except LinkError as exc:
        if cancelled():
            raise LinkError(403, guest_messages.ACCESS_REMOVED) from exc
        if exc.status not in (429, 502, 503, 504):
            raise
        payload = magnet_search_response([], query, kind, lookup)
        if cancelled():
            raise LinkError(403, guest_messages.ACCESS_REMOVED) from exc
        if "work" not in payload and not payload.get("works"):
            if exc.status == 429 or not payload.get("metadata_coverage"):
                raise
        payload["discovery_error"] = exc.message
        if exc.magnet_coverage:
            payload["magnet_coverage"] = dict(exc.magnet_coverage)
        return counted(payload, exc)
    if cancelled():
        raise LinkError(403, guest_messages.ACCESS_REMOVED)
    payload = counted(magnet_search_response(results, query, kind, lookup), results)
    if cancelled():
        raise LinkError(403, guest_messages.ACCESS_REMOVED)
    return payload


@dataclass(frozen=True)
class Source:
    kind: str
    identity: str

    @property
    def url(self) -> str:
        if self.kind == "youtube":
            return "https://www.youtube.com/watch?v=" + self.identity
        return "magnet:?xt=urn:btih:" + self.identity

    @property
    def label(self) -> str:
        return "YouTube video" if self.kind == "youtube" else "BitTorrent media"


def parse_link(value: object) -> Source:
    """Canonicalise allowlisted links; discard every untrusted ancillary URL."""
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= MAX_LINK:
        raise LinkError(400, "Enter one YouTube video or magnet link (up to 1500 characters).")
    value = value.strip()
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise LinkError(400, "A link must not contain whitespace or control characters.")
    try:
        parsed = urlsplit(value)
        query = parse_qs(parsed.query, max_num_fields=80)
        if parsed.scheme == "magnet":
            if parsed.netloc or parsed.path or parsed.fragment:
                raise ValueError
            xt = query.get("xt", [])
            if len(xt) != 1 or not xt[0].lower().startswith("urn:btih:"):
                raise LinkError(400, "Use a single BitTorrent v1 infohash magnet.")
            digest = xt[0][9:]
            if re.fullmatch(r"[0-9a-fA-F]{40}", digest):
                return Source("magnet", digest.lower())
            if re.fullmatch(r"[A-Za-z2-7]{32}", digest):
                return Source("magnet", base64.b32decode(digest.upper()).hex())
            raise LinkError(400, "The magnet infohash is invalid.")
        host = (parsed.hostname or "").lower()
        if (parsed.scheme != "https" or parsed.username is not None
                or parsed.password is not None or parsed.port not in (None, 443)):
            raise ValueError
        if host in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
            if parsed.path == "/watch":
                ids = query.get("v", [])
                identity = ids[0] if len(ids) == 1 else ""
            elif parsed.path.startswith("/shorts/"):
                identity = parsed.path[len("/shorts/"):]
            else:
                identity = ""
        elif host == "youtu.be":
            identity = parsed.path.removeprefix("/")
        else:
            identity = ""
        if VIDEO_ID.fullmatch(identity):
            return Source("youtube", identity)
    except LinkError:
        raise
    except (ValueError, UnicodeError):
        pass
    raise LinkError(400, "Only a single HTTPS YouTube video or BitTorrent v1 magnet is supported.")


def _component(raw: bytes) -> str:
    """Conservative portable torrent path component, never a path expression."""
    try:
        name = raw.decode("utf-8")
    except (AttributeError, UnicodeError):
        raise LinkError(422, "Torrent contains an unsupported filename.") from None
    if (not name or name in {".", ".."} or len(raw) > 180
            or name.rstrip(" .") != name or any(ord(c) < 32 or c in '/\\:*?"<>|' for c in name)
            or any(unicodedata.category(c).startswith("C") for c in name)
            or name.split(".")[0].rstrip(" ").upper() in {
                "CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                *(f"LPT{i}" for i in range(1, 10))}):
        raise LinkError(422, "Torrent contains an unsafe filename.")
    return name


_Bencode = bencode_lite.Bencode

@dataclass(frozen=True)
class TorrentMedia:
    info: bytes
    relative: Path
    index: int
    size: int
    offset: int = 0  # bytes before this file inside the torrent's piece space
    piece_length: int = 0
    total_length: int = 0
    piece_hashes: bytes = b""
    files: tuple = ()  # (relative path, torrent offset, size) of every file


def _parse_torrent(data: bytes, identity: str, *, max_files: int = MAX_FILES) -> tuple[bytes, dict, list, bytes, int]:
    """Authenticate one v1 torrent and validate every path before any use.

    Shared by the playback selection and the copy-only document selection;
    ``max_files`` bounds the scan count without weakening any per-file check.
    """
    if len(data) > 2 * 1024**2:
        raise ValueError("metadata size")
    parser = _Bencode(data)
    root = parser.read()
    if parser.pos != len(data) or not isinstance(root, dict) or parser.info is None:
        raise ValueError("metadata")
    if hashlib.sha1(parser.info).hexdigest() != identity:  # BitTorrent v1 identity
        raise ValueError("infohash")
    info = root[b"info"]
    if not isinstance(info, dict) or info.get(b"private") or b"meta version" in info:
        raise ValueError("private or unsupported torrent")
    name = _component(info[b"name"])
    # Alternative UTF-8 names could be interpreted differently by a tool.
    if b"name.utf-8" in info or b"symlink path" in info or b"attr" in info:
        raise ValueError("alternate or linked path")
    files = info.get(b"files")
    if files is None:
        files = [{b"length": info[b"length"], b"path": [info[b"name"]]}]
        prefix = ()
    else:
        if b"length" in info:
            raise ValueError("ambiguous single/multi file")
        prefix = (name,)
    if not isinstance(files, list) or not 1 <= len(files) <= max_files:
        raise ValueError("file count")
    if type(info.get(b"piece length")) is not int or not 0 < info[b"piece length"] <= 16 * 1024**2:
        raise ValueError("piece length")
    total = 0
    seen = set()
    entries = []
    for index, item in enumerate(files, 1):
        if not isinstance(item, dict) or any(k in item for k in (b"attr", b"symlink path", b"path.utf-8")):
            raise ValueError("linked or alternate file")
        parts = item[b"path"]
        size = item[b"length"]
        if (not isinstance(parts, list) or not 1 <= len(parts) <= 12
                or type(size) is not int or size < 0):
            raise ValueError("file metadata")
        relative = Path(*prefix, *(_component(part) for part in parts))
        key = unicodedata.normalize("NFC", str(relative)).casefold()
        if key in seen:
            raise ValueError("duplicate filename")
        seen.add(key)
        before = total
        total += size
        if total > MAX_BYTES:
            raise LinkError(413, "That torrent is larger than SmoothCast can handle.")
        entries.append((size, -index, relative, before))
    pieces = info.get(b"pieces")
    if (not isinstance(pieces, bytes) or not total
            or len(pieces) != 20 * ((total + info[b"piece length"] - 1) // info[b"piece length"])):
        raise ValueError("piece hashes")
    return parser.info, info, entries, pieces, total


def inspect_torrent(data: bytes, identity: str, *, prefer: int | None = None) -> TorrentMedia:
    """Authenticate metadata; choose the largest supported media file.

    ``prefer`` is a file number an addon named for this torrent (an episode in a
    season pack), counted from zero as Stremio counts. It is only a hint: it is taken when it is a supported media
    file that passed the same checks, and ignored otherwise.

    Refuse unsafe paths, symlinks, ambiguous duplicate filenames, excessive
    total size and file count before starting payload download. Root tracker
    and webseed fields are not reused: only the authenticated info survives.
    """
    try:
        info_bytes, info, entries, pieces, total = _parse_torrent(data, identity)
        candidates = [entry for entry in entries
                      if entry[0] and entry[2].suffix.lower() in MEDIA_SUFFIXES]
        if not candidates:
            raise LinkError(422, "Torrent contains no supported audio or video file.")
        named = [entry for entry in candidates if prefer is not None and -entry[1] == prefer + 1]
        size, neg_index, relative, offset = named[0] if named else max(candidates, key=lambda item: item[:2])
        return TorrentMedia(info_bytes, relative, -neg_index, size, offset,
                            info[b"piece length"], total, pieces,
                            tuple((path, start, length) for length, _, path, start in entries))
    except LinkError:
        raise
    except (KeyError, TypeError, ValueError, IndexError, RecursionError, OverflowError):
        raise LinkError(422, "Torrent metadata is invalid, unsafe or unsupported.") from None


def verified_container_duration(media: TorrentMedia, read_at, *, budget=32 * 1024**2, recover=None) -> float | None:
    """Probe only independently hash-verified bytes; bound reads and temporary memory.

    Shared pieces extending outside the selected file are not readable here.
    Their metadata remains unknown until the full torrent engine can supply them.
    """
    import matroska_index
    length, total, hashes = media.piece_length, media.total_length, media.piece_hashes
    if not 0 < length <= 16 * 1024**2 or not 0 < media.size <= total <= MAX_BYTES:
        return None
    if media.offset < 0 or media.offset + media.size > total or len(hashes) != 20 * (-(-total // length)):
        return None
    cache = {}
    spent = 0

    def verified(pos, size):
        nonlocal spent
        if pos < 0 or size <= 0 or pos + size > media.size:
            return None
        first, last = (media.offset + pos) // length, (media.offset + pos + size - 1) // length
        result = bytearray()
        for piece in range(first, last + 1):
            start = piece * length - media.offset
            count = min(length, total - piece * length)
            if start < 0 or start + count > media.size:
                return None
            if piece not in cache:
                if spent + count > budget or len(cache) >= 256:
                    return None
                spent += count
                data = read_at(start, count)
                expected = hashes[piece * 20:(piece + 1) * 20]
                if (not isinstance(data, bytes) or len(data) != count
                        or hashlib.sha1(data).digest() != expected):
                    # Optional #8195 hook: re-request from other peers, hash-verified.
                    try:
                        data = recover(piece, count, expected) if recover else None
                    except (OSError, ValueError):  # a failing peer fetch must not abort the probe
                        data = None
                    if not isinstance(data, bytes) or len(data) != count or hashlib.sha1(data).digest() != expected:
                        return None
                cache[piece] = data
            lo, hi = max(pos, start) - start, min(pos + size, start + count) - start
            result.extend(cache[piece][lo:hi])
        return bytes(result)

    suffix = media.relative.suffix.lower()
    if suffix in {".mp4", ".m4v", ".mov"}:
        return mp4_index.movie_duration(verified, media.size)
    if suffix in {".mkv", ".webm"}:
        return matroska_index.segment_duration(verified, media.size)
    return None


def _tree_bytes(root: Path) -> int:
    """Observe bounded staged size without following links or trusting names."""
    total = count = 0
    for directory, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            count += 1
            path = Path(directory) / name
            try:
                info = path.lstat()
            except FileNotFoundError:
                # A worker renames or removes temp/control files while it runs.
                if count > MAX_FILES * 2:
                    raise LinkError(422, "That download contains unsafe or too many files, so it was stopped.") from None
                continue
            if count > MAX_FILES * 2 or stat.S_ISLNK(info.st_mode):
                raise LinkError(422, "That download contains unsafe or too many files, so it was stopped.")
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
            elif not stat.S_ISDIR(info.st_mode):
                raise LinkError(422, "That download contains a file SmoothCast cannot play.")
    return total


def job_seconds(size: int) -> float:
    """Time allowance for a download of *size* bytes: never slower than 2 GiB in 30 minutes."""
    return min(float(MAX_JOB_SECONDS), MAX_SECONDS * max(1.0, size / SIZED_BYTES))


class _Relaunch(Exception):
    """The worker must restart with new arguments; ``until`` keeps the time it had earned."""

    def __init__(self, until: float) -> None:
        super().__init__()
        self.until = until


def _spare_bytes(directory: Path) -> int:
    """Bytes a new download may use while leaving the computer room to work."""
    return max(0, shutil.disk_usage(directory).free - START_RESERVE)


def _no_space(needed: int) -> LinkError:
    """Say how much free space a download needs. Rounded up, so that this much is enough."""
    size = f" ({needed / 1e9:.1f} GB)" if needed >= 1e8 else ""
    free = math.ceil((needed + START_RESERVE) / 1e8) / 10
    return LinkError(507, f"There is not enough space on the SmoothCast computer for that download{size}. "
                          f"Free some space: it needs {free:.1f} GB free to start.")


def _reserve_cache_capacity(root: Path) -> None:
    """Bound the number of retained jobs without deleting a possibly queued/playing file.

    Their size is bounded by free disk space alone. Count even old, unindexed
    job directories; eviction of a journal receipt never implies permission to
    unlink the corresponding media.
    """
    count = 0
    for directory in root.iterdir():
        if not JOB_ID.fullmatch(directory.name):
            continue
        count += 1
        metadata = directory.lstat()
        if not stat.S_ISDIR(metadata.st_mode) or count >= MAX_CACHE_DIRECTORIES:
            raise LinkError(507, "Acquisition cache requires owner review before more downloads.")


_LINK = "link"


def _place(folder: Path) -> object:
    """Which folder has this name now: its numbers, _LINK, or None."""
    try:
        info = folder.lstat()
    except OSError:
        return None
    # A Windows junction is a directory with the reparse attribute, and keeps the directory's own numbers.
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        return _LINK
    return (info.st_dev, info.st_ino) if stat.S_ISDIR(info.st_mode) else None


def _same_folder(folder: Path) -> Callable[[], None]:
    """Call this right after making a job's folder. What it returns raises once something else has its place.

    The job's folder stays the same folder from start to end: tools start in it and its files are removed by name."""
    made = _place(folder)

    def check() -> None:
        if made in (None, _LINK) or _place(folder) != made:
            raise LinkError(502, "The download failed, or the source is unavailable.")
    return check


def _remove_staging(folder: Path, same: Callable[[], None] | None = None, tries: int = 10) -> None:
    """Remove a job's folder. A tool that has only just ended can still have a file on its way into it.

    Of a link in its place only the link goes, and another folder stays as it is."""
    try:
        if same is not None:
            same()
    except LinkError:
        if _place(folder) == _LINK:
            try:
                os.unlink(folder)  # on Windows this removes a junction as well
            except OSError:
                pass
        return
    for _ in range(tries):
        shutil.rmtree(folder, ignore_errors=True)
        if not os.path.lexists(folder):
            return
        time.sleep(0.1)


@contextmanager
def _search_folder():
    folder = tempfile.mkdtemp(prefix="smoothcast-search-")
    same = _same_folder(Path(folder))
    try:
        yield folder
    finally:
        _remove_staging(Path(folder), same)


def _safe_media(root: Path, path: Path) -> Path:
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= MAX_BYTES
                or not path.resolve().is_relative_to(root.resolve())
                or path.suffix.lower() not in MEDIA_SUFFIXES):
            raise ValueError
    except (OSError, ValueError):
        raise LinkError(422, "The download did not produce a supported media file.") from None
    return path


def _search_text(value: object) -> str:
    if (not isinstance(value, str) or not 1 <= len(value.strip()) <= 200
            or any(unicodedata.category(ch).startswith("C") for ch in value)):
        raise LinkError(400, "Enter a YouTube search of 1 to 200 characters.")
    return value.strip()


def _search_offset(value: object) -> int:
    """A later page starts on a whole-page boundary within the depth bound."""
    if value is None:
        return 0
    if type(value) is not int or not 0 <= value <= SEARCH_MAX_OFFSET or value % SEARCH_LIMIT:
        raise LinkError(400, "That page of YouTube results is not available.")
    return value


def _search_label(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in value[:limit] if not unicodedata.category(ch).startswith("C")).strip()


class SearchRows(list):
    """Result rows; ``more`` says a later page may still hold videos."""
    more = False
    ranked = 0  # lines YouTube returned, filtered ones included


def youtube_results(raw: bytes, *, limit: int = SEARCH_OUTPUT_LIMIT) -> list[dict]:
    """Project flat metadata onto a small, safe, single-video result contract."""
    return [row for _, row in _youtube_rows(raw, limit)[:SEARCH_LIMIT]]


class SearchWalk:
    """One query's result list: YouTube re-ranks every deeper search, so a page is
    cut from what was already collected, never from a fresh ranking. Served rows
    stay put; the rest are ordered with every collected row as context (#9678)."""

    def __init__(self, query: str = "") -> None:
        self.query = query
        self.found: list[dict] = []  # YouTube's own order
        self.rows: list[dict] = []
        self.seen: set[str] = set()
        self.ends: dict[int, int] = {}  # where each served page stopped
        self.depth, self.ended, self.born = 0, False, time.monotonic()

    def start(self, offset: int) -> int:
        return self.ends.get(offset - SEARCH_LIMIT, min(offset, len(self.rows)))

    def wanted(self, offset: int) -> int:
        """How deep to search before serving ``offset``; 0 when the list already covers it."""
        if (self.ends.get(offset, 0) > self.start(offset) or self.ended or self.depth >= SEARCH_MAX_ROWS
                or len(self.rows) - self.start(offset) >= SEARCH_LIMIT):
            return 0
        # Every walk restarts at rank one: doubling keeps the number of walks small.
        grown = self.depth * 2 if self.depth > SEARCH_LIMIT + SEARCH_SURPLUS else 0
        return min(max(max(offset + SEARCH_LIMIT, self.depth) + SEARCH_SURPLUS, grown),
                   SEARCH_MAX_ROWS)

    def add(self, found: list[dict], depth: int, ranked: int) -> None:
        for row in found:
            if row["id"] not in self.seen:
                self.seen.add(row["id"])
                self.found.append(row)
        import youtube_order
        served = max(self.ends.values(), default=0)
        shown = {row["id"] for row in self.rows[:served]}
        self.rows[served:] = [row for row in youtube_order.ranked(self.query, self.found) if row["id"] not in shown]
        self.depth = max(self.depth, depth)
        self.ended = ranked < depth

    def page(self, offset: int) -> SearchRows:
        start = self.start(offset)
        end = self.ends.get(offset, 0)
        if end <= start:  # a new page; an empty one still marks where the next begins
            end = self.ends[offset] = max(start, min(start + SEARCH_LIMIT, len(self.rows)))
        page = SearchRows(dict(row) for row in self.rows[start:end])  # callers decorate rows
        page.more = offset < SEARCH_MAX_OFFSET and (
            len(self.rows) > end or (not self.ended and self.depth < SEARCH_MAX_ROWS))
        return page


def _youtube_rows(raw: bytes, limit: int = SEARCH_OUTPUT_LIMIT) -> list[tuple[int, dict]]:
    """Every playable single video in rank order, with its line position."""
    if len(raw) > limit:
        raise LinkError(502, "YouTube returned too much search data.")
    results: list[tuple[int, dict]] = []
    seen: set[str] = set()
    for rank, line in enumerate(raw.splitlines()):
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(row, dict):
            continue
        identity = row.get("id")
        if (not isinstance(identity, str) or not VIDEO_ID.fullmatch(identity)
                or identity in seen or row.get("_type") in ("playlist", "multi_video")
                or row.get("ie_key") not in (None, "Youtube")
                or row.get("is_live") is True or row.get("live_status") in ("is_live", "is_upcoming")):
            continue
        title = _search_label(row.get("title"), 200)
        if not title:
            continue
        channel = _search_label(row.get("channel") or row.get("uploader"), 100)
        duration = row.get("duration")
        seconds = (int(duration) if type(duration) in (int, float)
                   and 0 < duration <= MAX_SECONDS * 48 and math.isfinite(duration) else None)
        results.append((rank, {"id": identity, "title": title, "channel": channel, "duration": seconds}))
        seen.add(identity)
    return results


# Prefer Cast-compatible picture and sound up to 1080p, then a ready-made file.
# Both fixed selectors are independently matched by the packaged Ubuntu launcher.
YOUTUBE_SHARP = "bestvideo[height<=1080][vcodec^=avc1]+bestaudio[ext=m4a]"
YOUTUBE_READY = "best[height<=1080][ext=mp4]/best[height<=1080]"
YOUTUBE_FORMAT = f"{YOUTUBE_SHARP}/{YOUTUBE_READY}/bestvideo[height<=1080]+bestaudio"
_QUICKJS = Path("/usr/bin/qjs")


def _packaged() -> bool:
    return frozen_runtime.is_frozen() or frozen_runtime.in_flatpak()


def _js_runtime(tool: object) -> list[str]:
    """YouTube's own script needs a JavaScript runtime; yt-dlp looks only for Deno by itself (#10696).

    Only for the yt-dlp we install beside ourselves: an older one refuses the option. Like FFmpeg,
    QuickJS runs as yt-dlp's child, so inside the same sandbox.
    """
    ours = Path(str(tool)).parent == Path(sys.executable).parent
    bundled = frozen_runtime.bundled_program("qjs") if _packaged() else None
    program = bundled or (_QUICKJS if _QUICKJS.is_file() else None)
    return ["--js-runtimes", f"quickjs:{program}"] if ours and program else []


def _youtube_start(tool: object) -> list[str]:
    """How every yt-dlp call begins: nothing from outside the program is loaded.

    A package's own yt-dlp knows all of these; a source install's may be older. Ubuntu's helper
    takes each call only word for word (``YTDLP_CALLS`` in scripts/link_sandbox_bwrap.py).
    """
    packaged = ("--no-plugin-dirs", "--no-remote-components", "--no-js-runtimes") if _packaged() else ()
    return ["--ignore-config", *packaged, *_js_runtime(tool)]


def _youtube_search_command(launcher: str, executable: str, text: str, cancelled, *,
                            exact_video: bool = False, depth: int = SEARCH_LIMIT + SEARCH_SURPLUS,
                            record=None) -> list[dict]:
    """Metadata only (no media), bounded by a global slot, time and output budget."""
    if exact_video and not VIDEO_ID.fullmatch(text):
        return []
    if exact_video and cancelled():
        return []
    slot = _DURATION_SLOT if exact_video else _SEARCH_SLOT
    budget = EXACT_OUTPUT_LIMIT if exact_video else max(SEARCH_OUTPUT_LIMIT, depth * SEARCH_ROW_BYTES)
    if not slot.acquire(blocking=False):
        raise LinkError(429, "YouTube search is busy. Try again shortly.")
    try:
        with _search_folder() as directory:
            with tempfile.TemporaryFile(dir=directory) as output:
                command = [launcher, executable, *_youtube_start(executable), "--no-cache-dir",
                           "--no-cookies", "--no-cookies-from-browser",
                           "--no-playlist" if exact_video else "--flat-playlist",
                           "--skip-download", "--dump-json", "--no-warnings",
                           "--socket-timeout", "8", "--retries", "0", "--extractor-retries", "0",
                           "--", (f"https://www.youtube.com/watch?v={text}" if exact_video
                                  else f"ytsearch{depth}:{text}")]
                kwargs = {"start_new_session": True} if os.name == "posix" else {}
                process = subprocess.Popen(command, cwd=directory, stdin=subprocess.DEVNULL,
                                           stdout=output, stderr=subprocess.DEVNULL, **kwargs)
                deadline = time.monotonic() + (SEARCH_SECONDS if exact_video else search_seconds(depth))
                try:
                    while process.poll() is None:
                        if cancelled():
                            raise LinkError(403, guest_messages.ACCESS_REMOVED)
                        if time.monotonic() >= deadline:
                            raise LinkError(504, "YouTube search timed out. Try again.")
                        if os.fstat(output.fileno()).st_size > budget:
                            raise LinkError(502, "YouTube returned too much search data.")
                        time.sleep(0.05)
                    if process.returncode:
                        raise LinkError(502, "YouTube search is unavailable right now.")
                    output.seek(0)
                    found = output.read(budget + 1)
                    if not exact_video:
                        rows = SearchRows(row for _, row in _youtube_rows(found, budget))
                        rows.ranked = len(found.splitlines())
                        return rows
                    rows = youtube_results(found, limit=budget)
                    if len(rows) == 1 and rows[0]["id"] == text:
                        info = json.loads(found)
                        youtube_captions.remember_captions(text, info)
                        if record is not None:
                            record(info)  # the caller's own use of the full record
                    return rows
                finally:
                    if process.poll() is None:
                        try:
                            if os.name == "posix":
                                os.killpg(process.pid, signal.SIGKILL)
                            else:
                                process.kill()
                        except OSError:
                            pass
                        process.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        raise LinkError(503, guest_messages.YOUTUBE_OFF) from None
    finally:
        slot.release()


_CURL_REASONS = {6: "could not resolve the address", 7: "could not connect", 22: "the server refused the request",
                 35: "TLS handshake failed", 51: "TLS certificate check failed", 52: "empty reply",
                 56: "connection dropped", 60: "TLS certificate check failed", 126: "sandbox launcher cannot run curl",
                 127: "sandbox launcher or curl is missing"}


def _curl_reason(code: int) -> str:
    """A short cause for a failed sandboxed curl, so the host can tell DNS from a broken launcher (#8244)."""
    return _CURL_REASONS.get(code, f"curl exit {code}")


def _https_fetch(launcher: str, curl: str, url: str, limit: int, cancelled,
                   deadline: float, *, user_agent: str | None = None, etag: str | None = None,
                   max_seconds: int = 6, redirects: int = 2) -> bytes:
    """Public HTTPS only (fixed or validated by the caller), through the qualified egress sandbox."""
    with tempfile.TemporaryDirectory(prefix="smoothcast-fetch-") as directory:
        with tempfile.TemporaryFile(dir=directory) as output:
            seconds = max(1, min(max_seconds, int(deadline - time.monotonic())))
            command = [launcher, curl, "--disable", "--silent", "--show-error",
                       "--fail", "--location", "--max-redirs", str(redirects), "--proto", "=https",
                       "--proto-redir", "=https", "--max-time", str(seconds),
                       "--max-filesize", str(limit), "--", url]
            if user_agent is not None:
                command[3:3] = ["--user-agent", user_agent]
            if etag is not None:  # conditional fetch: status and ETag trail the body
                command[3:3] = ["--write-out", "\n%{http_code} %header{etag}"]
                if etag:
                    command[3:3] = ["--header", f"If-None-Match: {etag}"]
                limit += 256
            kwargs = {"start_new_session": True} if os.name == "posix" else {}
            process = subprocess.Popen(command, cwd=directory, stdin=subprocess.DEVNULL,
                                       stdout=output, stderr=subprocess.DEVNULL, **kwargs)
            try:
                while process.poll() is None:
                    if cancelled():
                        raise LinkError(403, guest_messages.ACCESS_REMOVED)
                    if time.monotonic() >= deadline:
                        raise LinkError(504, "The request timed out.")
                    if os.fstat(output.fileno()).st_size > limit:
                        raise OversizedResponse("The answer exceeded its size limit.")
                    time.sleep(0.05)
                if cancelled():
                    raise LinkError(403, guest_messages.ACCESS_REMOVED)
                if process.returncode == 28:
                    raise LinkError(504, "The request timed out.")
                if process.returncode == 63:  # --max-filesize
                    raise OversizedResponse("The answer exceeded its size limit.")
                if process.returncode:
                    raise LinkError(502, f"Source unavailable ({_curl_reason(process.returncode)}).")
                output.seek(0)
                data = output.read(limit + 1)
                if len(data) > limit:
                    raise OversizedResponse("The answer exceeded its size limit.")
                return data
            finally:
                if process.poll() is None:
                    try:
                        if os.name == "posix":
                            os.killpg(process.pid, signal.SIGKILL)
                        else:
                            process.kill()
                    except OSError:
                        pass
                    process.wait(timeout=5)


def _title_duration_result(query: tuple, fetch, cancelled, *, film_fallback=None) -> float | None:
    """Exact title identity, never first-result guesses; provider runtimes are estimates.

    TV episode metadata: TVmaze (https://www.tvmaze.com/api).
    Film metadata: Apple iTunes Search API. Editions can differ from the cast.
    """
    kind, name, first, second = query
    if cancelled():
        return None

    def normalized(value):
        return " ".join(re.findall(r"[^\W_]+", value.casefold())) if isinstance(value, str) else ""

    def seconds(value, multiplier):
        if type(value) not in (int, float) or not 0 < value <= 7 * 86400 / multiplier:
            return None
        return float(value * multiplier)

    def film_duration(year=None):
        if cancelled():
            return None
        def fallback():
            if film_fallback is not None and not cancelled():
                return film_fallback(name, year, fetch, cancelled)
            return None

        params = {"term": name, "media": "movie", "entity": "movie", "limit": 50}
        # An exact work can be absent from the default storefront. Never
        # use a regional retry to resolve ambiguity or qualify a bare title.
        for country in (None, "GB") if year is not None else (None,):
            if cancelled():
                return None
            if country:
                params["country"] = country
            try:
                data = fetch("https://itunes.apple.com/search?" + urlencode(params))
            except LinkError as exc:
                if exc.status not in (502, 503, 504):
                    raise
                if film_fallback is None and year is None:
                    raise
                continue
            except (OSError, ValueError, TimeoutError, subprocess.TimeoutExpired):
                if film_fallback is None and year is None:
                    raise
                continue
            rows = data.get("results") if isinstance(data, dict) else None
            if not isinstance(rows, list):
                continue
            matches = {(row["releaseDate"][:4], seconds(row.get("trackTimeMillis"), .001))
                       for row in rows[:50]
                       if isinstance(row, dict) and row.get("kind") == "feature-movie"
                       and normalized(row.get("trackName")) == normalized(name)
                       and isinstance(row.get("releaseDate"), str)
                       and re.fullmatch(r"\d{4}", row["releaseDate"][:4])
                       and (year is None or row["releaseDate"][:4] == str(year))}
            if year is not None:
                # Exact work already has a year: a catalogue row without a
                # usable runtime is absent evidence, not a conflicting edition.
                matches = {(release, runtime) for release, runtime in matches if runtime is not None}
            if not matches:
                continue
            if len(matches) != 1:
                return None  # conflicting positive editions: never mask ambiguity
            runtime = next(iter(matches))[1]
            if runtime:
                return runtime if not cancelled() else None
        return fallback()

    if kind in {"episode", "programme"}:
        # An explicit series premiere year distinguishes same-title remakes.
        qualified = re.fullmatch(r"(.+) \(((?:19[2-9]|20[0-4])\d)\)", name) if kind == "episode" else None
        show_name = qualified[1] if qualified else name
        def exact_show(show):
            if not isinstance(show, dict) or normalized(show.get("name")) != normalized(show_name):
                return False
            premiered = show.get("premiered")
            return not qualified or (isinstance(premiered, str) and premiered[:4] == qualified[2])

        try:
            rows = fetch("https://api.tvmaze.com/search/shows?" + urlencode({"q": show_name}))
        except LinkError as exc:
            if exc.status not in (502, 503, 504):
                raise
            rows = None  # isolated TV catalogue failure must not block independent film lookup
        except (OSError, ValueError, TimeoutError, subprocess.TimeoutExpired):
            rows = None
        if not isinstance(rows, list):
            # A failed TV provider must not prevent independent film metadata.
            # Explicit episodes still require a verified series identity.
            return film_duration() if kind == "programme" else None
        ids = {row["show"]["id"] for row in rows[:50]
               if isinstance(row, dict) and isinstance(row.get("show"), dict)
               and exact_show(row["show"])
               and type(row["show"].get("id")) is int and row["show"]["id"] > 0}
        if not ids and kind == "programme":
            # Bare titles may identify feature films rather than TV series.
            # Only accept a unique exact release and runtime, never a remake guess.
            return film_duration()
        if len(ids) != 1 or cancelled():
            return None
        show_id = next(iter(ids))
        if kind == "programme":
            # A series-level estimate needs corroboration; do not assume a
            # standard slot length or accept a similarly named programme.
            shows = [row["show"] for row in rows[:50]
                     if isinstance(row, dict) and isinstance(row.get("show"), dict)
                     and row["show"].get("id") == show_id
                     and normalized(row["show"].get("name")) == normalized(name)]
            if len(shows) != 1:
                return None
            show = shows[0]
            if show.get("type") in {"News", "Sports", "Talk Show"}:
                return None
            typical = seconds(show.get("runtime"), 60)
            average = seconds(show.get("averageRuntime"), 60)
            if typical and average and abs(typical - average) <= typical * .1:
                return average
            return None
        episode = fetch(f"https://api.tvmaze.com/shows/{show_id}/episodebynumber?"
                        + urlencode({"season": first, "number": second}))
        if (isinstance(episode, dict) and episode.get("season") == first
                and episode.get("number") == second):
            return seconds(episode.get("runtime"), 60)
        return None
    if kind == "film":
        return film_duration(first)
    return None


def _read_only_isolated(provider) -> bool:
    """True only for a provider that can verify the read-only launcher; any other provider is not isolated."""
    verify = getattr(provider, "_read_only_verified", None)
    return bool(callable(verify) and verify("curl", getattr(provider, "search_curl", None)))


def catalogue_title_duration(query: tuple, cancelled, *, provider=None) -> float | None:
    """Read-only title catalogue: qualified launcher or fixed-origin HTTPS."""
    if not CommandProvider._platform_supported() or cancelled():
        return None
    isolated = _read_only_isolated(provider)
    if not isolated and os.environ.get("SMOOTHCAST_LINK_SANDBOX"):
        return None  # respect an explicitly selected launcher policy
    if not _TITLE_DURATION_SLOT.acquire(blocking=False):
        return None
    try:
        deadline = time.monotonic() + 12

        from wikimedia_duration import film_duration

        def fetch(url):
            if cancelled() or time.monotonic() >= deadline:
                return None
            # Reserve budget for independent fallback requests. One slow
            # catalogue must not consume the full lookup deadline.
            # A film fallback requires two distinct Wikidata requests. Give
            # primary storefronts at most two seconds each and reserve the
            # remaining eight seconds for independently identifying the work.
            wikidata = url.startswith("https://www.wikidata.org/w/api.php?")
            request_deadline = min(deadline, time.monotonic() + (4 if wikidata else 2))
            if not isolated:
                from catalogue_https import shared_json
                return shared_json(url, cancelled, request_deadline)
            options = ({"user_agent": "SmoothCast/2 (https://github.com/gmanldn/smoothcast)"}
                       if wikidata else {})
            raw = _https_fetch(provider.launcher, provider.search_curl, url,
                                 SEARCH_OUTPUT_LIMIT, cancelled, request_deadline, **options)
            return json.loads(raw)

        return _title_duration_result(query, fetch, cancelled, film_fallback=film_duration)
    except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired):
        return None
    finally:
        _TITLE_DURATION_SLOT.release()


def catalogue_title_metadata(query: tuple, cancelled, *, provider=None) -> dict | None:
    """Resolve one exact rich title record through the existing fixed-origin budget."""
    if not CommandProvider._platform_supported() or cancelled():
        return None
    isolated = _read_only_isolated(provider)
    if not isolated and os.environ.get("SMOOTHCAST_LINK_SANDBOX"):
        return None
    if not _TITLE_DURATION_SLOT.acquire(blocking=False):
        return None
    try:
        deadline = time.monotonic() + 12

        def fetch(url):
            if cancelled() or time.monotonic() >= deadline:
                return None
            wikidata = url.startswith("https://www.wikidata.org/w/api.php?")
            request_deadline = min(deadline, time.monotonic() + (4 if wikidata else 2))
            if not isolated:
                from catalogue_https import shared_json
                return shared_json(url, cancelled, request_deadline)
            options = ({"user_agent": "SmoothCast/2 (https://github.com/gmanldn/smoothcast)"}
                       if wikidata else {})
            raw = _https_fetch(provider.launcher, provider.search_curl, url,
                                 SEARCH_OUTPUT_LIMIT, cancelled, request_deadline, **options)
            return json.loads(raw)

        from external_identify import metadata
        from wikimedia_duration import film_metadata, film_imdb_id
        record = metadata(query, fetch, cancelled, film_fallback=film_metadata)
        if (record and record.get("kind") == "film" and record.get("year")
                and record.get("provider") != "Wikidata"
                and not record.get("imdb_id") and not cancelled()):
            try:
                imdb_id = film_imdb_id(record["title"], record["year"], fetch, cancelled)
            except (LinkError, OSError, ValueError, TimeoutError, subprocess.TimeoutExpired):
                imdb_id = None
            if isinstance(imdb_id, str) and re.fullmatch(r"tt[0-9]{7,10}", imdb_id):
                record["imdb_id"] = imdb_id
                provenance = record.setdefault("provenance", {})
                provenance["imdb_id"] = "Wikidata"
        return record if not cancelled() else None
    except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired):
        return None
    finally:
        _TITLE_DURATION_SLOT.release()


_VERIFY_OUTPUT = 1024 * 1024  # a few short fields for each stream


class _CancelledBy(threading.Event):
    """The probe runner's cancel event, answered by a job's ``cancelled`` check."""

    def __init__(self, cancelled: Callable[[], bool]):
        super().__init__()
        self._cancelled = cancelled

    def is_set(self) -> bool:
        return self._cancelled()


class CommandProvider:
    """Real command adapters; only an owner-configured isolation launcher may run them.

    Launcher contract: receive executable + argv, deny local/private network
    destinations and filesystem access outside staging/required runtime,
    enforce a hard disk quota and terminate the entire process tree. The
    application cannot verify an arbitrary launcher's OS security policy.
    Never enable this on an untrusted host without that policy.
    """
    def __init__(self, kinds=(), *, launcher=None):
        raw = launcher or os.environ.get("SMOOTHCAST_LINK_SANDBOX", "")
        if not raw:
            try:
                import link_provision
                raw = link_provision.default_launcher()
            except Exception:  # noqa: BLE001 - no provisioned launcher means no sandbox
                raw = ""
        self.launcher = (str(raw) if raw and Path(raw).is_absolute()
                         and Path(raw).is_file() and os.access(raw, os.X_OK) else "")
        # The service starts an installed interpreter directly, not via venv
        # activation. Its PATH need not contain the installed console scripts.
        if frozen_runtime.is_frozen() and sys.platform.startswith(("linux", "win32", "darwin")):
            youtube = frozen_runtime.bundled_program("yt-dlp")  # never another copy from PATH (#10696)
        else:
            youtube = None
            if (sys.platform.startswith("linux") and sys.prefix != sys.base_prefix
                    and not os.environ.get("SMOOTHCAST_LINK_SANDBOX")):
                youtube = shutil.which(str(Path(sys.executable).parent / "yt-dlp"))
            youtube = youtube or shutil.which("yt-dlp")
        self.tools = {"youtube": youtube,
                      "magnet": link_tools.find("aria2c")}
        self.probe = media_tools.find_media_tool("ffprobe")
        self.search_curl = shutil.which("curl")
        self.kinds = frozenset(kinds)
        self._walks: dict[str, SearchWalk] = {}
        self._walk_lock = threading.Lock()
        self._publisher_retry = magnet_cache.PublisherRetry()
        self.playback_state = None  # optional callable -> playback dict (#8193); None keeps defaults

    def _isolation_verified(self, kind: str) -> bool:
        """A passing isolation check for this launcher and the current worker tools."""
        try:
            import link_sandbox_probe
            engine = self.tools.get(kind)
            required = {"ffprobe": self.probe}
            if kind == "youtube":
                required["yt-dlp"] = engine
            elif kind == "magnet":
                required["aria2c"] = engine
                required["curl"] = self.search_curl
            return (bool(self.launcher) and all(required.values())
                    and link_sandbox_probe.is_verified(self.launcher, required))
        except Exception:  # noqa: BLE001 - an unverifiable sandbox counts as not verified
            return False

    @staticmethod
    def _platform_supported() -> bool:
        """Only advertise acquisition where the supported install paths exist."""
        return sys.platform.startswith(("linux", "darwin", "win32", "cygwin"))

    def readiness(self) -> dict:
        """Cheap local prerequisites only; never runs programs or contacts a source."""
        readiness = {}
        for kind in ("youtube", "magnet"):
            verified = self._isolation_verified(kind)
            requirements = [
                ("yt-dlp" if kind == "youtube" else "aria2c", self.tools[kind]),
                ("ffprobe", self.probe),
                ("curl", self.search_curl if kind == "magnet" else True),
                ("owner-configured isolation launcher", self.launcher),
                ("qualified isolation (run smoothcast --link-check --qualify)",
                 not self.launcher or verified),
                ("supported platform (Linux, macOS or Windows)", self._platform_supported()),
            ]
            readiness[kind] = {
                "enabled_by_owner": kind in self.kinds,
                "engine_present": bool(self.tools[kind]),
                "probe_present": bool(self.probe),
                "launcher_configured": bool(self.launcher),
                "isolation_verified": verified,
                "missing": [name for name, present in requirements if not present],
            }
        return readiness

    def capabilities(self) -> dict:
        return {kind: row["enabled_by_owner"] and not row["missing"]
                for kind, row in self.readiness().items()}

    def _read_only_verified(self, name: str, executable: str | None) -> bool:
        """Verify the exact tool and launcher for read-only metadata."""
        if not self._platform_supported() or not self.launcher or not executable:
            return False
        import link_sandbox_probe
        return link_sandbox_probe.is_verified(self.launcher, {name: executable})

    def _search_verified(self, kind: str, name: str, executable: str | None) -> bool:
        return kind in self.kinds and self._read_only_verified(name, executable)

    def search_available(self) -> bool:
        return self._search_verified("youtube", "yt-dlp", self.tools["youtube"])

    def search_youtube(self, value: object, cancelled, offset: int = 0) -> list[dict]:
        text, offset = _search_text(value), _search_offset(offset)
        if not self.search_available():
            raise LinkError(503, guest_messages.YOUTUBE_OFF)
        key = text.casefold()
        with self._walk_lock:
            walk = self._walks.pop(key, None)
            if walk is None or (not offset and time.monotonic() - walk.born > SEARCH_WALK_TTL):
                walk = SearchWalk(text)
            depth = walk.wanted(offset)
        if depth:
            found = _youtube_search_command(self.launcher, str(self.tools["youtube"]), text, cancelled,
                                            depth=depth)
        with self._walk_lock:
            walk = self._walks.pop(key, walk)  # another guest may have stored it meanwhile
            if depth:
                walk.add(found, depth, getattr(found, "ranked", len(found)))
            page = walk.page(offset)
            if walk.rows or (walk.depth and not walk.ended):
                self._walks[key] = walk
                while len(self._walks) > SEARCH_WALKS:
                    del self._walks[next(iter(self._walks))]
        return page

    def youtube_metadata(self, video_id: str, cancelled) -> dict | None:
        """Exact public video display facts; no download or browser credentials."""
        if not isinstance(video_id, str) or not VIDEO_ID.fullmatch(video_id) or cancelled():
            return None
        if self._read_only_verified("yt-dlp", self.tools["youtube"]):
            try:
                rows = _youtube_search_command(self.launcher, str(self.tools["youtube"]),
                                               video_id, cancelled, exact_video=True)
                if len(rows) == 1 and rows[0]["id"] == video_id and not cancelled():
                    return rows[0]
            except (LinkError, OSError, ValueError):
                # Extraction can be blocked while public oEmbed still answers.
                pass
        if cancelled() or not self._read_only_verified("curl", self.search_curl):
            return None
        try:
            url = ("https://www.youtube.com/oembed?format=json&url="
                   "https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3D" + video_id)
            raw = _https_fetch(self.launcher, str(self.search_curl), url, 64 * 1024,
                                 cancelled, time.monotonic() + 6)
            data = json.loads(raw)
            if (not isinstance(data, dict) or data.get("provider_name") != "YouTube"
                    or data.get("type") != "video" or cancelled()):
                return None
            title = _search_label(data.get("title"), 200)
            # Do not accept an oEmbed response naming a different thumbnail identity.
            thumb = data.get("thumbnail_url")
            if not isinstance(thumb, str) or thumb not in {
                f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
                f"https://i.ytimg.com/vi/{video_id}/sddefault.jpg",
                f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg",
            }:
                return None
            return {"id": video_id, "title": title,
                    "channel": _search_label(data.get("author_name"), 100),
                    "duration": None} if title else None
        except (LinkError, OSError, ValueError, RecursionError):
            return None

    def youtube_duration(self, video_id: str, cancelled) -> float | None:
        """Exact public video metadata only, with the existing qualified sandbox."""
        if not isinstance(video_id, str) or not VIDEO_ID.fullmatch(video_id):
            return None
        # The observation layer already checks the external metadata switch.
        # Guest search has a separate permission and remains gated in search_youtube.
        if cancelled() or not self._read_only_verified("yt-dlp", self.tools["youtube"]):
            return None
        rows = _youtube_search_command(self.launcher, str(self.tools["youtube"]),
                                       video_id, cancelled, exact_video=True)
        if len(rows) != 1 or rows[0]["id"] != video_id:
            return None
        return rows[0]["duration"]

    def title_duration(self, query: tuple, cancelled) -> float | None:
        return catalogue_title_duration(query, cancelled, provider=self)

    def magnet_search_available(self) -> bool:
        return self._search_verified("magnet", "curl", self.search_curl)

    def search_magnets(self, value: object, cancelled, on_source=None) -> list[dict]:
        """Search reviewed open-film publishers and host addons independently (#10379)."""
        if not isinstance(value, str) or not 3 <= len(value.strip()) <= 200:
            raise LinkError(400, "Enter a search of 3 to 200 characters.")
        text = _search_text(value)
        if not self.magnet_search_available():
            raise LinkError(503, "Magnet discovery is unavailable in this room. Try again later.")
        # A parenthesised year selects an edition. Bare digits belong to the title (#10620).
        title, edition = find_query.split_year(text)
        query_key = (" ".join(re.findall(r"[^\W_]+", title.casefold())), edition)

        def current():
            policy = magnet_sources.Policy().read()
            addons = stremio_addons.Registry().active()
            try:
                mine = indexers.Registry().active()
            except OSError:   # Settings says why; the other sources still search
                mine = []
            return policy, addons, (query_key, json.dumps(policy, sort_keys=True), stremio_addons.signature(addons),
                                    indexers.signature(mine)), mine

        policy, addons, key, mine = current()
        publisher_on = policy["webtorrent"]
        publisher_matches = _publisher_matches(text) if publisher_on else ()
        have_addons = any(addon["manifest"]["stream"] for addon in addons)
        coverage = _magnet_coverage(have_addons, bool(publisher_matches), publisher_on=publisher_on,
                                    have_indexers=bool(mine))
        if not have_addons and not publisher_matches and not mine:
            raise LinkError(503, NO_STREAM_ADDON if publisher_on else NO_SOURCE_ON, magnet_coverage=coverage)
        self._refresh_trackers()
        limit = policy["result_limit"]
        cached = _MAGNET_CACHE.get(key)
        def require_current():
            if cancelled():
                raise LinkError(403, guest_messages.ACCESS_REMOVED)
            if current()[2] != key:
                raise LinkError(409, "Magnet settings changed. Search again.")

        require_current()
        if cached is not None:
            if on_source is None:
                result = MagnetSearchResults(cached)
                # Only a source that was really searched has a cached answer (#10463).
                result.coverage = {source: "cached" if state == "searched" else state for source, state in (
                    getattr(cached, "coverage", None) or _magnet_coverage(
                        have_addons, bool(publisher_matches), "cached", publisher_on=publisher_on,
                        have_indexers=bool(mine))).items()}
                result.indexer_report = getattr(cached, "indexer_report", None)
                return result
            # An explicit streamed Find is a refresh: show what is held, then ask again.
            on_source("retained", cached[:limit])

        attempts: dict[str, int] | None = None
        indexer_report: dict[str, int] | None = None

        def held(reason):
            """What a failed refresh may still show: unexpired, same policy and addons, marked incomplete."""
            rows = _MAGNET_CACHE.get(key) if cached and current()[2] == key else None
            if cancelled():
                raise LinkError(403, guest_messages.ACCESS_REMOVED)
            if rows is None:
                return None
            kept = MagnetSearchResults(rows[:limit])
            kept.complete, kept.reason = False, reason
            kept.coverage, kept.addon_attempts, kept.indexer_report = dict(coverage), attempts, indexer_report
            return kept

        try:
            _take_search_slot()
        except LinkError as exc:
            kept = held(exc.message)
            if kept is None:
                exc.magnet_coverage = dict(coverage)
                raise
            return kept
        sent: set[str] = set()

        def publish_current(source, rows):
            require_current()
            fresh = []
            for row in rows:
                if len(sent) >= limit:
                    break
                if row["id"] not in sent:
                    sent.add(row["id"])
                    fresh.append(row.copy())
            if fresh:
                on_source(source, fresh)

        publisher_scope = None
        publisher_future = None
        publisher_answer = None
        lane: indexers.Search | None = None

        def collect():
            """Show what the publisher and the indexers have so far, while the addons are still asked."""
            collect_publisher()
            if lane is not None and on_source is not None and (arrived := lane.fresh()):
                publish_current("indexers", arrived)

        def collect_publisher():
            nonlocal publisher_answer
            if (publisher_answer is None and publisher_future is not None
                    and publisher_future.done() and not publisher_future.cancelled()):
                publisher_answer = publisher_future.result() or ([], False)
                if on_source is not None:
                    publish_current("webtorrent", publisher_answer[0])
        try:
            require_current()
            if publisher_matches:
                runtime = task_runtime.shared()
                publisher_scope = runtime.scope(deadline=6.0)
                deadline = time.monotonic() + 5.5
                scope = publisher_scope
                publisher_future = runtime.submit("catalogue", scope, lambda worker_scope:
                    self._publisher_results(publisher_matches,
                                            lambda: cancelled() or worker_scope.revoked, deadline))
            if mine:
                lane = indexers.Search(text, mine, cancelled, time.monotonic() + SEARCH_SECONDS - SEARCH_SETTLE_SECONDS)
            options = {"on_wait": collect} if (publisher_matches or lane) and on_source is not None else {}
            rows, complete = self._addon_lane(
                text, addons, cancelled, publish_current if on_source is not None else None, limit, **options)()
            addon_complete = complete
            attempts = getattr(rows, "attempts", None)
            if have_addons:
                coverage["addons"] = getattr(rows, "coverage", "") or _source_coverage(rows, addon_complete)
            publisher_complete = True
            if publisher_matches:
                # Independent bounded lane. Keep good addon results if the publisher
                # fails, and prefer authenticated publisher identity for duplicate hashes.
                publisher_rows, publisher_complete = [], False
                if publisher_future is not None:
                    wait([publisher_future], timeout=max(0.0, deadline - time.monotonic()))
                    collect_publisher()
                    if publisher_answer is not None:
                        publisher_rows, publisher_complete = publisher_answer
                require_current()
                coverage["webtorrent"] = _source_coverage(publisher_rows, publisher_complete)
                merged = {row["id"]: row for row in rows}
                merged.update((row["id"], row) for row in publisher_rows)
                rows = list(merged.values())
                complete = complete and publisher_complete
            if lane is not None:
                mined = lane.finish((lambda found: publish_current("indexers", found)) if on_source is not None else None)
                require_current()
                coverage["indexers"], indexer_report = mined.coverage, mined.report
                # A torrent another source already named keeps that row; most reported seeds first across both.
                known = {row["id"] for row in rows}
                rows = sorted([*rows, *(row for row in mined if row["id"] not in known)],
                              key=lambda row: -row.get("reported_seeders", 0))
                complete = complete and mined.complete
        finally:
            if lane is not None:
                lane.cancel()
            if publisher_scope is not None:
                publisher_scope.cancel()
            _release_search_slot()
        if cancelled():
            raise LinkError(403, guest_messages.ACCESS_REMOVED)
        if not rows and not complete:
            silent = _silent_sources(bool(publisher_matches), coverage)
            kept = held(silent)
            if kept is not None:
                return kept
            failure = LinkError(502, silent, magnet_coverage=coverage)
            failure.addon_attempts, failure.indexer_report = attempts, indexer_report
            raise failure
        require_current()
        found = MagnetSearchResults(rows)
        found.complete = complete
        found.coverage, found.addon_attempts, found.indexer_report = dict(coverage), attempts, indexer_report
        if not publisher_complete:
            found.reason = ("The reviewed open-film provider did not complete; some results may be missing."
                            if addon_complete else "The reviewed open-film provider and some addons did not complete.")
        self._measure_seeds(found, policy, cancelled)
        require_current()
        found.sort(key=lambda row: find_query.title_order(text, row.get("title")))
        del found[limit:]
        # An incomplete answer is never replayed for a query; submit still needs the listed title and size.
        _MAGNET_CACHE.put(key if complete else ("rows", *key), found)
        if complete and not found:   # "nothing" is an answer too: stop replaying the older one
            _MAGNET_CACHE.discard(key)
        return found

    def _publisher_results(self, entries, cancelled, deadline):
        """Authenticate only pinned open-film metainfo; never fetch media in Find."""
        rows, complete = [], True
        for title, slug, digest in entries:
            if cancelled() or time.monotonic() >= deadline:
                return rows, False
            if not self._publisher_retry.ready(digest):
                complete = False
                continue
            try:
                raw = _https_fetch(self.launcher, str(self.search_curl),
                                   f"https://webtorrent.io/torrents/{slug}.torrent",
                                   2 * 1024**2, cancelled, deadline, redirects=0)
                media = inspect_torrent(raw, digest)
            except (LinkError, OSError) as exc:
                if cancelled() or (isinstance(exc, LinkError) and exc.status == 403):
                    return rows, False
                self._publisher_retry.failed(digest)
                complete = False
                continue
            if cancelled():
                return rows, False
            self._publisher_retry.succeeded(digest)
            rows.append({"id": digest, "title": title, "size": media.size,
                         "source": "WebTorrent · Blender Foundation", "kind": "film",
                         "format": media.relative.suffix[1:].upper(),
                         "seeders": None, "seed_provenance": "unknown"})
        return rows, complete

    def _addon_lane(self, text: str, addons: list[dict], cancelled, on_source, cap: int, *, on_wait=None):
        """Ask the host's Stremio addons on their own lane (#9462).

        Returns a call that waits for ``(rows, complete)``; it never raises for an
        addon that failed. While it waits it reports each addon's new rows to
        ``on_source`` as that addon answers, on the waiting thread, ``cap`` in all.
        """
        if not any(addon["manifest"]["stream"] for addon in addons):
            return lambda: ([], True)
        launcher, curl = self.launcher, str(self.search_curl)
        deadline = time.monotonic() + SEARCH_SECONDS - SEARCH_SETTLE_SECONDS
        runtime = task_runtime.shared()
        scope = runtime.scope(deadline=SEARCH_SECONDS)

        def stopped():
            return cancelled() or scope.revoked or time.monotonic() >= deadline

        def fetch(url: str, limit: int) -> bytes:
            return _https_fetch(launcher, curl, url, limit, stopped, deadline, max_seconds=10)

        def at_once(jobs):
            futures = [runtime.submit("addons", scope, lambda _scope, job=job: job()) for job in jobs]
            wait([future for future in futures if future is not None],
                 timeout=max(0.0, deadline - time.monotonic()) + 1)
            return [future.result() if future is not None and future.done() and not future.cancelled()
                    else None for future in futures]

        arrived: queue.SimpleQueue = queue.SimpleQueue()   # rows per answer; None ends the wait
        options = {} if on_source is None else {"on_answer": arrived.put}
        future = runtime.submit("catalogue", scope, lambda _scope: stremio_addons.search(
            text, addons, fetch, stopped, at_once=at_once, **options))
        answer: list = []
        sent: set[str] = set()

        def relay(rows):
            fresh = [row for row in rows if row["id"] not in sent][:max(0, cap - len(sent))]
            if on_source is not None and fresh and not cancelled():
                sent.update(row["id"] for row in fresh)
                on_source("addons", [row.copy() for row in fresh])

        def join():
            if not answer:
                rows, complete = [], False
                try:
                    if future is not None:
                        until = deadline + 1
                        future.add_done_callback(lambda _: arrived.put(None))
                        while not cancelled():
                            remaining = until - time.monotonic()
                            if remaining <= 0:
                                break
                            if on_wait is not None:
                                on_wait()
                            try:
                                batch = arrived.get(timeout=min(0.05, remaining) if on_wait is not None else remaining)
                            except queue.Empty:
                                if on_wait is not None:
                                    continue
                                break
                            if batch is None:
                                break
                            relay(batch)
                        if on_wait is not None:
                            on_wait()
                        if future.done() and not future.cancelled():
                            result = future.result()
                            # Runtime.submit can return None after a worker failure
                            # or revocation. That is not an empty successful search.
                            if result is not None:
                                rows, complete = result
                finally:
                    scope.cancel()
                answer.append((rows, complete))
                relay(rows)
            return answer[0]

        return join


    def addon_manifest(self, url: str) -> bytes:
        """Fetch one addon manifest the host is installing, through the qualified curl."""
        if not self._read_only_verified("curl", self.search_curl):
            raise OSError("Addons need the qualified search worker and curl on this computer.")
        try:
            return _https_fetch(self.launcher, str(self.search_curl), url, stremio_addons.MAX_MANIFEST_BYTES,
                                  lambda: False, time.monotonic() + 8)
        except LinkError as exc:
            raise LinkError(502, "That addon address did not answer. Check the link and try again.") from exc

    def maintain_public_catalogue(self, active):
        """Room maintenance keeps the owner's trackers measured and the daily check fresh."""
        if active() and self.magnet_search_available():
            self._refresh_trackers(active=active)


    def _measure_seeds(self, rows: list[dict], policy: dict, cancelled) -> None:
        """Scrape each result on the best proven trackers, then sort by measured seeders (stable)."""
        book = tracker_book.Book()
        ranked = book.owner_ranked(policy["trackers"], schemes=("https",))[:6]
        listed = [row for row in rows if len(row["id"]) == 40]   # an indexer's .torrent has no infohash until picked
        if not ranked or not rows:
            return
        launcher, curl = self.launcher, str(self.search_curl)

        runtime = task_runtime.shared()
        scope = runtime.scope(deadline=5.0)
        deadline = time.monotonic() + 5.0

        def measure(identities):
            def work(worker_scope):
                def stopped():
                    return worker_scope.cancelled or cancelled()

                def fetch(url: str, limit: int) -> bytes:
                    if stopped():
                        raise LinkError(504, "Seed observation expired.")
                    return _https_fetch(launcher, curl, url, limit, stopped,
                                          # ends before the publish cut: a slow tracker keeps earlier counts
                                          min(deadline - 0.5, time.monotonic() + 3))

                if stopped():
                    return None
                counts = tracker_probe.seeders_many(fetch, ranked, identities)
                return None if stopped() else (counts, time.time())

            return runtime.submit("magnet_seed_probe", scope, work)

        futures = {}
        try:
            # One scrape covers many rows, so every row fits the window with few requests.
            for start in range(0, len(listed), tracker_probe.SCRAPE_BATCH):
                if scope.cancelled or cancelled():
                    break
                batch = listed[start:start + tracker_probe.SCRAPE_BATCH]
                future = measure([row["id"] for row in batch])
                if future is not None:
                    futures[future] = batch
            done, _ = wait(futures, timeout=max(0.0, deadline - time.monotonic()))
            # Workers never own a result row. Only completed observations from
            # this request can be published, even if a tracker ignores cancellation.
            if not cancelled():
                for future in done:
                    if future.cancelled():
                        continue
                    observation = future.result()
                    if observation is None:
                        continue
                    counts, observed_at = observation
                    for row in futures[future]:
                        count = counts.get(row["id"])
                        if type(count) is int and count >= 0:
                            row.update(seeders=count, seeders_observed_at=observed_at,
                                       seed_provenance="observed")
        finally:
            scope.cancel()
        rows.sort(key=lambda row: -(row["seeders"] if row.get("seed_provenance") == "observed" else -1))

    def _refresh_trackers(self, *, active=lambda: True) -> None:
        """Start the daily check and re-measure the owner's trackers when due; never waits."""
        self.refresh_daily(active=active)
        if not active():
            return
        owner = magnet_sources.Policy().read()["trackers"]
        if tracker_book.Book().owner_due_for_probe(owner, 1):   # re-measured every few hours
            self.test_trackers(owner, force=False, active=active)

    def test_trackers(self, owner, *, force: bool = True, active=lambda: True) -> bool:
        """Measure the owner's own announce trackers in the background (#9559); True when started.

        Uses the same qualified curl and the same harmless scrape as the managed check.
        Nothing is measured when the egress tool is not verified.
        """
        if not active() or not self._read_only_verified("curl", self.search_curl):
            return False
        launcher, curl = self.launcher, str(self.search_curl)

        def enabled():
            return active() and self.launcher == launcher and str(self.search_curl) == curl

        def fetch(url: str, limit: int) -> bytes:
            if not enabled():
                raise LinkError(403, guest_messages.ACCESS_REMOVED)
            return _https_fetch(launcher, curl, url, limit, lambda: not enabled(), time.monotonic() + 6)

        return owner_trackers.test_in_background(fetch, owner, force=force, active=enabled)

    def refresh_daily(self, *, active=lambda: True) -> None:
        """Start the day's source check through the qualified curl, or not at all."""
        if not active() or not self._read_only_verified("curl", self.search_curl):
            return
        launcher, curl = self.launcher, str(self.search_curl)

        def fetch(url: str, limit: int) -> bytes:
            # GitHub and Wikimedia ask for a named agent; the SPARQL query takes about 8 s.
            if not active():
                raise LinkError(403, guest_messages.ACCESS_REMOVED)
            return _https_fetch(launcher, curl, url, limit, lambda: not active(), time.monotonic() + 25,
                                  user_agent="SmoothCast/2 (https://github.com/gmanldn/smoothcast)", max_seconds=20)

        find_extras.refresh_in_background(fetch)

    def readiness_text(self, kind: str) -> str:
        row = self.readiness()[kind]
        if row["missing"]:
            return "Missing: " + ", ".join(row["missing"]) + "."
        return ("Worker configured; OS isolation is not verified. "
                + ("Enabled on next room restart." if row["enabled_by_owner"] else "Owner permission is off."))

    def _run(self, executable, args, directory, cancelled, progress, deadline, watch=None, needed=0,
             retune=None, started=None):
        if cancelled():
            raise LinkError(409, guest_messages.DOWNLOAD_CANCELLED)
        spare = _spare_bytes(directory)
        if not spare or spare < needed:
            raise _no_space(needed)
        started = time.monotonic() if started is None else started
        # The worker reports the real size as it goes, and a larger file earns more time.
        until = [deadline]
        command = [self.launcher, str(executable), *args]
        kwargs = {"start_new_session": True} if os.name == "posix" else {}
        try:
            process = subprocess.Popen(command, cwd=directory, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kwargs)
        except OSError:
            raise LinkError(503, guest_messages.LINK_DOWNLOADS_UNAVAILABLE) from None

        refused: list[int] = []

        def read_progress():
            assert process.stdout is not None
            try:
                while line := process.stdout.readline(4096):
                    if big := re.search(rb"File is larger than max-filesize \(([0-9]+) bytes", line):
                        refused.append(int(big[1]))   # yt-dlp leaves out a file over the limit it was given
                    yt = re.search(rb"SC_PROGRESS ([0-9]+) ([0-9]+|NA)", line)
                    bt = re.search(rb"\[#\w+ ([0-9]+)B/([0-9]+)B", line)
                    match = yt or bt
                    if match:
                        try:
                            done = int(match[1])
                            total = int(match[2]) if match[2].isdigit() else None
                            if total:
                                until[0] = max(until[0], started + job_seconds(total))
                            progress(done, total)
                        except Exception:  # noqa: BLE001 - keep draining or the worker blocks on a full pipe
                            continue
            except (OSError, ValueError):
                return

        runtime = task_runtime.shared()
        reader_scope = runtime.scope(deadline=float(MAX_JOB_SECONDS))

        def read_progress_task(_scope: task_runtime.Scope) -> None:
            read_progress()

        reader = None
        try:
            reader = runtime.spawn_daemon(
                "link-acquisition-progress", reader_scope, read_progress_task,
                thread_name="link-acquisition-progress",
            )
            if reader is None:
                raise LinkError(503, guest_messages.LINK_DOWNLOADS_UNAVAILABLE)
            next_watch = 0.0
            while process.poll() is None:
                if cancelled():
                    raise LinkError(409, guest_messages.DOWNLOAD_CANCELLED)
                if time.monotonic() >= until[0]:
                    raise LinkError(504, "The download took too long and was stopped.")
                if _tree_bytes(directory) > MAX_BYTES or shutil.disk_usage(directory).free < FREE_RESERVE:
                    raise LinkError(507, "The SmoothCast computer ran out of space, so the download was stopped.")
                if (watch is not None or retune is not None) and time.monotonic() >= next_watch:
                    next_watch = time.monotonic() + 1.0
                    due = False
                    try:
                        if watch is not None:
                            watch()
                        due = retune is not None and retune()
                    except Exception:  # noqa: BLE001 - a status probe must never fail the download
                        pass
                    if due:
                        raise _Relaunch(until[0])
                time.sleep(LOOK_SECONDS)
            reader.join(timeout=1)
            if refused:
                raise (_no_space(sum(refused)) if sum(refused) > spare
                       else LinkError(413, "The download is larger than its allowance."))
            if process.returncode:
                raise LinkError(502, "The download failed, or the source is unavailable.")
            if _tree_bytes(directory) > MAX_BYTES:
                raise LinkError(413, "The downloaded file is larger than the download limit.")
        finally:
            if process.poll() is None:
                try:
                    if os.name == "posix":
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                except OSError:
                    pass
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            reader_scope.cancel()
            if reader is not None:
                reader.join(timeout=1)
            if process.stdout is not None:
                process.stdout.close()

    def _verify_media(self, path: Path, directory: Path, cancelled: Callable[[], bool]) -> None:
        """Refuse a finished download that ffprobe cannot read as audio or video."""
        # ffprobe receives a local file, with network protocols disabled. A busy host never costs the
        # finished download: it waits for a slot until one is free or the job is cancelled.
        stop = _CancelledBy(cancelled)
        try:
            result = media_probe_runner.in_background(
                media_probe_runner._ffprobe_cancellable,
                [str(self.launcher), str(self.probe), "-v", "error", "-protocol_whitelist", "file,pipe",
                 "-show_entries", "stream=codec_type,nb_frames,start_time", "-of", "json", str(path)],
                stop, timeout=30, max_stdout=_VERIFY_OUTPUT, cwd=directory, wait=math.inf, stop=stop)
            found = json.loads(result.stdout or "{}") if not result.returncode else {}
            media_probe_runner.check_json_shape(found)
            media_probe_runner.check_index(found)
            kinds = {stream.get("codec_type") for stream in found.get("streams", ())}
        except media_probe_runner.StreamError as error:
            if cancelled():
                raise LinkError(409, guest_messages.DOWNLOAD_CANCELLED) from None
            if isinstance(error, media_probe_runner.ProbeBusy):
                raise LinkError(503, media_probe_runner.BUSY) from None
            text = str(error)
            raise LinkError(422, text if text == media_probe_runner.UNREADABLE
                            else "The acquired media could not be verified.") from None
        except (ValueError, TypeError, AttributeError, RecursionError):
            raise LinkError(422, media_probe_runner.UNREADABLE) from None
        if not {"audio", "video"} & kinds:
            raise LinkError(422, "The acquired file has no readable audio or video stream.")

    def _download_at_live_limit(self, tool, args, live, control, directory, cancelled, progress,
                                deadline, needed, **extra):
        """``_run`` the torrent download, restarting it when playback changes its limit (#10113).

        aria2 resumes from its ``control`` file; rehashing is skipped then, so a restart costs a
        struggling cast no disk reads."""

        def command():
            # Read at each launch: the buffer may have changed while the metadata resolved.
            resumable = control.is_file()
            return [f"--check-integrity={'false' if resumable else 'true'}"
                    if arg.startswith("--check-integrity=") else
                    "--max-overall-download-limit=" + live.launch()
                    if arg.startswith("--max-overall-download-limit=") else arg for arg in args]

        return self._run_at_live_limit(tool, command, live, directory, cancelled, progress,
                                       deadline, needed, **extra)

    def _run_at_live_limit(self, tool, command, live, directory, cancelled, progress,
                           deadline, needed=0, **extra):
        """``_run`` ``command()``, rebuilt and restarted each time ``live`` is due (#10113)."""
        if self.playback_state:
            extra.update(retune=live.due, started=time.monotonic())
        if needed:
            extra["needed"] = needed
        while True:
            try:
                return self._run(tool, command(), directory, cancelled, progress, deadline, **extra)
            except _Relaunch as relaunch:
                deadline = relaunch.until
                extra.pop("needed", None)  # the space check ran; partial bytes are ours

    supports_frontier = True
    supports_early_metadata = True
    supports_arrival = True  # hands up the download's layout for a verified reader (#8196)

    def acquire(self, source: Source, directory: Path, stage, progress, cancelled, frontier=None,
                metadata=None, byte_cap=None, arrival=None) -> Path:
        limit = MAX_BYTES if byte_cap is None else min(MAX_BYTES, byte_cap)  # speculative ceiling (#8193)
        if not self.capabilities().get(source.kind):
            raise LinkError(503, guest_messages.LINK_DOWNLOADS_UNAVAILABLE)
        deadline = time.monotonic() + MAX_SECONDS
        tool = self.tools[source.kind]
        same = _same_folder(directory)

        def held() -> bool:
            """Asked before every start of a tool, and while it runs."""
            same()
            return cancelled()
        if source.kind == "youtube":
            limit = max(1, min(limit, _spare_bytes(directory)))
            stage("downloading")
            live = torrent_bandwidth.LiveLimit(self.playback_state, default="")

            def fetch(choice, share):
                largest = max(1, min(limit, _spare_bytes(directory) // share))
                args = [
                    "--no-cache-dir", "--no-playlist", "--no-cookies",
                    "--no-cookies-from-browser", "--match-filter", "!is_live",
                    "--max-filesize", str(largest), "--socket-timeout", "20",
                    "--retries", "2", "--format", choice,
                    "--restrict-filenames", "--output", "%(title).100B.%(ext)s",
                    "--newline", "--progress", "--progress-template",
                    "download:SC_PROGRESS %(progress.downloaded_bytes)s %(progress.total_bytes)s",
                    "--", source.url,
                ]

                def command():
                    rate = live.launch()
                    return [*_youtube_start(tool), *(["--limit-rate", rate] if rate else []), *args]

                self._run_at_live_limit(tool, command, live, directory, held, progress, deadline)
                same()
                candidates = [p for p in directory.iterdir() if p.suffix.lower() in MEDIA_SUFFIXES]
                if len(candidates) != 1:
                    raise LinkError(422, "The source did not produce exactly one media file.")
                film = _safe_media(directory, candidates[0])
                if film.stat().st_size > limit:
                    raise LinkError(413, "The downloaded file is larger than the download limit.")
                return film

            try:
                path = fetch(YOUTUBE_FORMAT, 2)
            except LinkError as failed:
                if (failed.status not in (413, 422, 502, 507) or held()
                        or time.monotonic() >= deadline):
                    raise
                for left in directory.iterdir():
                    if left.is_symlink() or left.is_file():
                        left.unlink()
                path = fetch(YOUTUBE_READY, 1)
            if not frozen_runtime.keep_inherited_access(path):
                raise LinkError(422, "The downloaded file could not be made private, so it was not kept.")
        else:
            # Do not pass guest-supplied trackers/webseeds to the worker.
            # First download only metadata, authenticate and inspect it.
            policy = magnet_sources.Policy().read()
            book = tracker_book.Book()
            ranked = book.owner_ranked(policy["trackers"])
            # Trackers the addon listed for this torrent follow the owner's own (#9462).
            hints = stremio_addons.hints_for(source.identity)
            ranked = [*ranked, *(u for u in hints["trackers"] if u not in ranked)]
            live = torrent_bandwidth.LiveLimit(self.playback_state)
            common = [
                "--no-conf=true", "--enable-rpc=false", "--seed-time=0",
                *magnet_sources.tracker_options(policy, ranked),
                "--enable-dht6=false", "--bt-enable-lpd=false",
                "--enable-peer-exchange=false", "--file-allocation=none",
                "--bt-max-peers=32",
                "--max-overall-download-limit=" + live.launch(),
                "--max-overall-upload-limit=128K", "--summary-interval=1",
                "--human-readable=false", "--bt-stop-timeout=120",
                "--dht-file-path=" + str(directory / "dht.dat"),
                "--dir=" + str(directory), "--allow-overwrite=false",
                "--auto-file-renaming=false",
            ]
            stage("resolving")
            self._run(tool, [*common, "--bt-metadata-only=true", "--bt-save-metadata=true",
                             "--", source.url], directory, held, progress, deadline)
            same()
            torrent_file = directory / (source.identity + ".torrent")
            if not torrent_file.is_file() or torrent_file.is_symlink() or torrent_file.stat().st_size > 2 * 1024**2:
                raise LinkError(422, "No valid BitTorrent metadata was received.")
            selected = inspect_torrent(torrent_file.read_bytes(), source.identity, prefer=hints["file"])
            if selected.size > limit:
                raise LinkError(413, "The download is larger than its allowance.")
            clean = directory / "verified-source.torrent"
            clean.write_bytes(b"d4:info" + selected.info + b"e")
            payload = directory / "payload"
            payload.mkdir(mode=0o700)
            stage("downloading")
            progress(0, selected.size)
            if arrival is not None:
                arrival(payload, selected)
            watch = None
            if frontier is not None or metadata is not None:
                # aria2 names it after the torrent's top directory, not the selected file.
                control = payload / (selected.relative.parts[0] + ".aria2")
                next_probe = 0.0
                reported = False

                def watch():
                    nonlocal next_probe, reported
                    if frontier is not None:
                        frontier(*torrent_frontier.read_playable(
                            control, selected.offset, selected.size, TAIL_PROBE_BYTES))
                    if (metadata is None or reported or cancelled() or time.monotonic() < next_probe
                            or selected.relative.suffix.lower() not in {".mp4", ".m4v", ".mov", ".mkv", ".webm"}):
                        return
                    next_probe = time.monotonic() + 5.0
                    partial = _safe_media(payload, payload / selected.relative)
                    with partial.open("rb") as stream:
                        def read_at(pos, count):
                            stream.seek(pos)
                            return stream.read(count)

                        seconds = verified_container_duration(selected, read_at)
                    if seconds is not None and 0 < seconds <= MAX_SECONDS * 48 and not cancelled():
                        metadata(seconds)
                        reported = True
            # aria2 names it after the torrent's top directory, not the selected file.
            self._download_at_live_limit(
                tool, bt_download_args(common, payload, selected.index, str(clean)), live,
                payload / (selected.relative.parts[0] + ".aria2"), directory, held, progress,
                deadline, needed=selected.size, **({"watch": watch} if watch else {}))
            same()
            path = _safe_media(payload, payload / selected.relative)
            if path.stat().st_size != selected.size:
                raise LinkError(422, "Torrent media size does not match verified metadata.")
        stage("verifying")
        if held():
            raise LinkError(409, guest_messages.DOWNLOAD_CANCELLED)
        self._verify_media(path, directory, cancelled)
        return path


# aria2 fetches a torrent rarest-first, so a partial file is not a playable prefix. Head and tail
# pieces first bring the first seconds and the container index (MP4 moov at the end, MKV Cues)
# in before the bulk; true sequential streaming is #2364's next slice.
TAIL_PROBE_BYTES = 8 * 1024 * 1024  # matches the tail window prioritised below
# The control file is how the verified prefix is seen, and aria2 saves it every 60 s by default.
BT_STREAM_ORDER = ("--bt-prioritize-piece=head=8M,tail=8M", "--auto-save-interval=1")


def bt_download_args(common: list[str], payload: Path, file_index: int, torrent: str) -> list[str]:
    """aria2c arguments for the verified single-file download (metadata options reused)."""
    options = [opt for opt in common if not opt.startswith("--dir=")]
    return [*options, *BT_STREAM_ORDER, "--dir=" + str(payload),
            "--select-file=" + str(file_index), "--check-integrity=true", "--", torrent]


@dataclass
class _Job:
    id: str
    owner: str
    request: str
    source: Source
    stage: str = "pending"
    title: str = ""
    received: int | None = None
    total: int | None = None
    rate: int | None = None
    measured_at: float = 0.0
    measured_bytes: int = 0   # byte count at measured_at: the rate window's baseline
    started_at: float = field(default_factory=time.monotonic)  # for the live elapsed timer
    ended_at: float = 0.0
    playable: int = 0      # contiguous bytes from the start that are verified (torrents)
    tail_ready: bool = False
    container_duration: float | None = None  # declared movie timeline; not decoder admission
    catalogue_size: int | None = None  # advisory search metadata, not transfer total
    search_seeds: int | None = None
    search_seeds_at: float | None = None
    error: str = ""
    # Verified retained media (#590): byte size and SHA-256 taken before the first
    # queue dispatch. The file is found again by content, never by a stored name.
    size: int = 0
    digest: str = ""
    home: str = ""  # id of the job whose directory holds the media (reuse jobs)
    interrupted: bool = False  # stopped by room shutdown, not by a user (#3900)
    speculative: bool = False  # idle-time prefetch (#8193): never queued, yields to any user job
    byte_cap: int | None = None  # speculative transfer ceiling handed to the provider
    cancel: threading.Event = field(default_factory=threading.Event)
    cast: dict | None = None  # "Cast now" intent (#8641): memory only, a restart drops it


def cast_intent(value: object, owner: str) -> dict | None:
    """Validate a "Cast now" request; ``owner`` is the session that clicked."""
    if value is None:
        return None
    target, batch, rank = (value.get(k) for k in ("target", "batch", "rank")) \
        if isinstance(value, dict) else (None, None, None)
    if (not isinstance(target, str) or not SHA256.fullmatch(target) or not isinstance(batch, str)
            or not REQUEST_ID.fullmatch(batch) or type(rank) is not int or not 0 <= rank < 100):
        raise LinkError(400, "Cast now request is invalid.")
    return {"owner": owner, "target": target, "batch": batch, "rank": rank}


JOURNAL_SCHEMA = 1
INTERRUPTED_MESSAGE = "Interrupted by a room restart. Use Retry to download it again."
# "blocked": accepted, but no qualified worker yet (#10581). Nothing external has run.
BLOCKED_MESSAGE = ("Waiting for a download worker on the SmoothCast computer. The host can set it up in "
                   "Settings → Maintenance; this starts by itself when the worker is ready.")
# After a restart or an ended session nobody is there to act for, so it needs one click.
BLOCKED_ORPHAN_MESSAGE = ("Waiting for a download worker on the SmoothCast computer. Once the host has set it up in "
                          "Settings → Maintenance, use Retry to start it.")
BLOCKED_POLL_SECONDS = 5.0
SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def _adoptable(job: _Job) -> bool:
    """A restart-interrupted row lost its owner (sessions are not persisted), so
    any active guest may retry it (#3900). Crash-restored failed rows never qualify."""
    return not job.owner and job.interrupted and job.stage == "cancelled"


def _display_title(value: str, source: Source) -> str:
    return re.sub(re.escape(source.identity), "[source]", value, flags=re.I) or source.label


def _sha256(path: Path, cancelled: Callable[[], bool]) -> str:
    import hashlib

    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while chunk := stream.read(1 << 20):
            if cancelled():
                raise LinkError(409, guest_messages.DOWNLOAD_CANCELLED)
            digest.update(chunk)
    return digest.hexdigest()
JOURNAL_BYTES = 64 * 1024
JOB_ID = re.compile(r"[0-9a-f]{24}\Z")


class _JobJournal:
    """Private single-writer receipt log; a restart never replays delivery.

    Hold the OS lock until the previous worker exits, not merely until its
    room closes. No session keys, requests, titles or file paths are stored.
    """
    def __init__(self, root: Path):
        import cache_privacy

        self.path = root / "acquisition-journal.json"
        self.fd = None
        # Finished magnets whose receipt was evicted: still listed, like uploads (#9122).
        # One per job directory, so MAX_CACHE_DIRECTORIES bounds it. No names or paths.
        self.history: list[dict] = []
        cache_privacy.ensure_private_directory(root)
        lock = root / ".acquisition.lock"
        if lock.is_symlink():
            raise ValueError("Unsafe acquisition lock")
        fd = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0), 0o600)
        try:
            metadata = os.fstat(fd)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                raise ValueError("Invalid acquisition lock")
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                if metadata.st_uid != os.getuid():
                    raise ValueError("Acquisition lock belongs to another user")
                os.fchmod(fd, 0o600)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:  # noqa: BLE001 - close the descriptor then re-raise
            os.close(fd)
            raise
        self.fd = fd

    def close(self):
        if self.fd is not None:
            fd, self.fd = self.fd, None
            os.close(fd)

    def load(self):
        import json

        if self.path.is_symlink():
            raise ValueError("Unsafe acquisition journal")
        try:
            fd = os.open(self.path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                         | getattr(os, "O_NONBLOCK", 0))
        except FileNotFoundError:
            return []
        try:
            metadata = os.fstat(fd)
            if (not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1
                    or metadata.st_size > JOURNAL_BYTES):
                raise ValueError("Invalid acquisition journal file")
            if os.name != "nt":
                if metadata.st_uid != os.getuid():
                    raise ValueError("Acquisition journal belongs to another user")
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "rb") as stream:
                fd = -1
                content = stream.read(JOURNAL_BYTES + 1)
            if len(content) > JOURNAL_BYTES:
                raise ValueError("Acquisition journal exceeds limit")
            data = json.loads(content)
        finally:
            if fd >= 0:
                os.close(fd)
        if (not isinstance(data, dict) or type(data.get("schema")) is not int
                or data["schema"] != JOURNAL_SCHEMA or not isinstance(data.get("jobs"), list)
                or len(data["jobs"]) > MAX_RECORDS):
            raise ValueError("Unsupported acquisition journal")
        jobs = []
        seen = set()
        for record in data["jobs"]:
            if not isinstance(record, dict):
                raise ValueError("Invalid acquisition receipt")
            ident, kind, identity, stage = (record.get(k) for k in ("id", "kind", "identity", "stage"))
            if (not isinstance(ident, str) or not JOB_ID.fullmatch(ident) or ident in seen
                    or not isinstance(kind, str) or kind not in {"youtube", "magnet"}
                    or not isinstance(identity, str) or not isinstance(stage, str)
                    or stage not in TERMINAL | {"pending", "resolving", "downloading", "verifying", "queueing"}):
                raise ValueError("Invalid acquisition receipt")
            source = Source(kind, identity)
            if parse_link(source.url) != source:
                raise ValueError("Noncanonical acquisition source")
            seen.add(ident)
            error = ""
            interrupted = False
            if stage in {"queueing", "delivery_uncertain"}:
                stage = "delivery_uncertain"
                error = "Previous queue delivery was not confirmed. Check recovered Up Next; not replayed."
            elif stage == "ready":
                error = "Previously accepted by the room; check recovered Up Next."
            elif stage == "cancelled" and record.get("interrupted") is True:
                # Additive field: older journals lack it and stay plain cancelled.
                interrupted, error = True, INTERRUPTED_MESSAGE
            elif stage == "pending" and record.get("blocked") is True:
                # Additive field: an older build reads this row as interrupted, never as corrupt.
                stage, error = "blocked", BLOCKED_ORPHAN_MESSAGE
            elif stage not in TERMINAL:
                stage = "failed"
                error = "Interrupted by a room restart. Any room participant can retry or remove it."
            elif stage == "failed":
                error = "Previous acquisition failed. Any room participant can retry or remove it."
            job = _Job(ident, "", "", source, stage=stage, title=source.label, error=error,
                       interrupted=interrupted)
            # Additive field: a restart must not turn a prefetch into a listed download.
            job.speculative = record.get("speculative") is True
            size, digest, home = (record.get(k) for k in ("size", "sha256", "home"))
            if (stage == "ready" and type(size) is int and 0 < size <= MAX_BYTES
                    and isinstance(digest, str) and SHA256.fullmatch(digest)
                    and (home is None or (isinstance(home, str) and JOB_ID.fullmatch(home)))):
                job.size, job.digest, job.home = size, digest, home or ""
            jobs.append(job)
        self.history = self._history_entries(data.get("history"))
        return jobs

    @staticmethod
    def _history_entries(raw) -> list[dict]:
        """Optional listing data: a bad entry is dropped and never disables downloads."""
        entries = []
        for row in raw[-MAX_CACHE_DIRECTORIES:] if isinstance(raw, list) else []:
            if not isinstance(row, dict):
                continue
            ident, identity, size, home = (row.get(k) for k in ("id", "identity", "size", "home"))
            if (all(isinstance(v, str) and JOB_ID.fullmatch(v) for v in (ident, home))
                    and isinstance(identity, str) and re.fullmatch(r"[0-9a-f]{40}", identity)
                    and type(size) is int and 0 < size <= MAX_BYTES):
                entries.append({"id": ident, "identity": identity, "size": size, "home": home})
        return entries

    def save(self, jobs):
        import cache_privacy

        if self.fd is None:
            raise OSError("Acquisition journal is closed")
        cache_privacy.write_private_json_atomic(self.path, {
            "schema": JOURNAL_SCHEMA,
            "jobs": [{"id": job.id, "kind": job.source.kind, "identity": job.source.identity,
                      "stage": "pending" if job.stage == "blocked" else job.stage,
                      **({"blocked": True} if job.stage == "blocked" else {}),
                      **({"interrupted": True} if job.interrupted and job.stage == "cancelled" else {}),
                      **({"speculative": True} if job.speculative else {}),
                      # Content identity only: no file name or path is persisted.
                      **({"size": job.size, "sha256": job.digest,
                          **({"home": job.home} if job.home else {})}
                         if job.digest else {})} for job in jobs],
            **({"history": self.history} if self.history else {}),
        })


def _update_draining():
    raise LinkError(503, "SmoothCast is restarting for an update. Retry shortly.")


class LinkJobs:
    """One bounded worker per room; snapshots expose no URL, hash or path."""
    def __init__(self, root: Path, provider, deliver: Callable, owner_active: Callable):
        self.root = Path(root)
        self.provider = provider
        self.deliver = deliver
        self.owner_active = owner_active
        self._lock = threading.RLock()
        self._jobs: OrderedDict[str, _Job] = OrderedDict()
        self._requests: OrderedDict[tuple[str, str], str] = OrderedDict()
        self._worker: threading.Thread | None = None
        self._worker_scope: task_runtime.Scope | None = None
        self._worker_started = False
        self._blocked_scope: task_runtime.Scope | None = None
        self._closed = False
        self._revision = 0
        self._journal = None
        self._journal_error = False
        self._arriving: dict[str, ArrivingFile] = {}  # memory only, while "downloading"
        try:
            self._journal = _JobJournal(self.root)
            self._jobs.update((job.id, job) for job in self._journal.load())
        except (OSError, ValueError, RecursionError):
            # Preserve damaged or busy storage; never start another writer.
            self._journal_error = True
            self._release_journal()

    def rebind_busy(self) -> bool:
        """Only healthy, occupied journals can benefit from waiting for idle."""
        with self._lock:
            return (not self._closed and not self._journal_error
                    and (self._worker is not None or self._working()))

    def rebind_idle_provider(self, provider) -> bool:
        """Publish a newly qualified or installed worker without replacing the journal.

        Admission and the worker lifecycle share this lock. A pending or
        delivering job must finish on its original provider; never cancel it.
        A blocked job has touched no provider: it starts on the new one.
        """
        with self._lock:
            if (self._closed or self._journal_error or self._worker is not None
                    or self._working()):
                return False
            if provider.kinds != self.provider.kinds:
                return False
            current = self.provider.capabilities()
            fresh = provider.capabilities()
            if any(ok and not fresh.get(kind) for kind, ok in current.items()):
                return False
            if not self._assets(provider) - self._assets(self.provider):
                return False
            self.provider = provider
            self._revision += 1
            self._start_blocked()
            return True

    @staticmethod
    def _assets(provider) -> set[str]:
        """What a provider can do or has installed: downloads, search and local tools."""
        found = {kind for kind, ok in provider.capabilities().items() if ok}
        for name in ("search_available", "magnet_search_available"):
            check = getattr(provider, name, None)
            if callable(check) and check():
                found.add(name)
        tools = getattr(provider, "tools", None) or {}
        found.update("tool:" + name for name, path in tools.items() if path)
        found.update(name for name in ("probe", "search_curl", "launcher") if getattr(provider, name, None))
        return found

    def _working(self) -> bool:
        """Caller holds _lock. A job in, or queued for, the worker; blocked rows are neither."""
        return any(job.stage not in TERMINAL | {"blocked"} for job in self._jobs.values())

    def _owner_enabled(self, kind: str) -> bool:
        """The host's own switch for this source; a provider without one admits only when ready."""
        return kind in getattr(self.provider, "kinds", ())

    def admits(self, kind: str) -> bool:
        """Whether a new link of this kind is taken now: started, or kept as a waiting row (#10581)."""
        return bool(self.capabilities().get(kind)) or self._owner_enabled(kind)

    def _orphaned(self, job: _Job) -> bool:
        """A blocked row whose submitter is gone (a restart, an ended session) is shared work."""
        return job.stage == "blocked" and not (job.owner and self.owner_active(job.owner))

    def _start_blocked(self) -> bool:
        """Caller holds _lock. Start blocked rows whose submitter is still here and worker is ready.

        Returns whether any submitter is still waiting. Restored rows have no
        session to act for, so they wait for an explicit Retry (#3900).
        """
        ready, started, waiting = self.capabilities(), [], False
        for job in self._jobs.values():
            if job.stage != "blocked" or self._orphaned(job):
                continue
            if ready.get(job.source.kind):
                started.append(job)
            else:
                waiting = True
        for job in started:
            self._change(job, stage="pending", error="", started_at=time.monotonic())
        # A failed save turns pending rows into visible failures and starts nothing.
        if started and self._save() and self._worker is None:
            self._start_worker(started[0])
        return waiting

    def _watch_blocked(self) -> None:
        """Caller holds _lock. One owned waiter while a submitter waits: start-up
        qualification can make the current provider ready without a rebind."""
        if self._blocked_scope is not None:
            return
        runtime = task_runtime.shared()
        scope = self._blocked_scope = runtime.scope()

        def run(owner_scope: task_runtime.Scope) -> None:
            try:
                while not owner_scope.wait(BLOCKED_POLL_SECONDS):
                    with self._lock:
                        if self._closed or self._journal_error or not self._start_blocked():
                            # Under the lock, so a new blocked row always gets its own waiter.
                            self._blocked_scope = None
                            return
            finally:
                with self._lock:
                    if self._blocked_scope is owner_scope:
                        self._blocked_scope = None

        if runtime.spawn_daemon("room-link-blocked", scope, run, thread_name="room-link-blocked") is None:
            scope.cancel()
            self._blocked_scope = None

    def capabilities(self):
        if self._journal_error or self._closed:
            return {"youtube": False, "magnet": False}
        return self.provider.capabilities()

    def search_available(self) -> bool:
        # Read-only discovery has no dependency on the download journal.
        if self._closed:
            return False
        available = getattr(self.provider, "search_available", None)
        return bool(available()) if callable(available) else bool(
            self.capabilities().get("youtube") and callable(getattr(self.provider, "search_youtube", None)))

    def search_youtube(self, owner: str, value: object, offset: object = 0) -> list[dict]:
        text, offset = _search_text(value), _search_offset(offset)
        search = getattr(self.provider, "search_youtube", None)
        if not self.search_available() or not callable(search):
            raise LinkError(503, guest_messages.YOUTUBE_OFF)

        def cancelled():
            return self._closed or not self.owner_active(owner)

        if cancelled():
            raise LinkError(403, guest_messages.ACCESS_REMOVED)
        results = search(text, cancelled, offset=offset) if offset else search(text, cancelled)
        if cancelled():
            raise LinkError(403, guest_messages.ACCESS_REMOVED)
        return results

    def magnet_search_available(self) -> bool:
        available = getattr(self.provider, "magnet_search_available", None)
        return bool(not self._closed and callable(available) and available())

    def search_magnets(self, owner: str, value: object, on_source=None) -> list[dict]:
        search = getattr(self.provider, "search_magnets", None)
        if not self.magnet_search_available() or not callable(search):
            raise LinkError(503, "Magnet search is unavailable in this room.")
        def cancelled():
            return self._closed or not self.owner_active(owner)
        if cancelled():
            raise LinkError(403, guest_messages.ACCESS_REMOVED)
        def report(source, rows):
            if on_source is not None and not cancelled():
                on_source(source, rows)

        options = {}
        if on_source is not None:
            options["on_source"] = report
        results = search(value, cancelled, **options)
        if cancelled():
            raise LinkError(403, guest_messages.ACCESS_REMOVED)
        return results

    def storage_available(self):
        return not self._journal_error and not self._closed

    def _save(self):
        """Caller holds _lock. A failed write prevents new external work."""
        if self._journal_error or self._journal is None:
            return False
        try:
            self._journal.save(self._jobs.values())
            return True
        except (OSError, ValueError):
            self._journal_error = True
            for job in self._jobs.values():
                if job.stage == "pending":
                    self._change(job, stage="failed", error="The SmoothCast computer could not save the download. Try again shortly.")
            self._revision += 1
            return False

    def _release_journal(self):
        if self._journal is not None:
            self._journal.close()
            self._journal = None

    @update_admission.shared.wrap(_update_draining)
    def submit(self, owner: str, value: object, request: object, *, cast: object = None) -> str:
        source = parse_link(value)
        intent = cast_intent(cast, owner)
        if not isinstance(request, str) or not REQUEST_ID.fullmatch(request):
            raise LinkError(400, "Submission identifier is invalid.")
        if not self.owner_active(owner):
            raise LinkError(401, guest_messages.ACCESS_REMOVED)
        with self._lock:
            if self._closed:
                raise LinkError(503, "The room is shutting down.")
            if self._journal_error:
                raise LinkError(503, "The SmoothCast computer could not save the download. Try again shortly.")
            # Replaying a recorded receipt is not admission of new work.
            # A transient worker failure must not obscure an accepted request.
            receipt = self._requests.get((owner, request))
            if receipt is not None:
                job = self._jobs.get(receipt)
                if job is not None:
                    if job.source != source:
                        raise LinkError(409, "Submission identifier was already used for another link.")
                    return job.id
            blocked = not self.capabilities().get(source.kind)
            if blocked and not self._owner_enabled(source.kind):
                raise LinkError(503, guest_messages.LINK_DOWNLOADS_UNAVAILABLE)
            return self._enqueue(owner, source, request, cast=intent, blocked=blocked)

    @staticmethod
    def _shared_failed(job):
        """Failed room acquisitions are shared work, not private possessions."""
        return job.stage == "failed"

    @update_admission.shared.wrap(_update_draining)
    def retry(self, owner: str, job_id: object, *, host: bool = False) -> str:
        """One explicit retry of a failed/cancelled row; never a second download.

        The canonical source is already stored privately, so no raw URL is needed.
        A safe local fallback reuses verified retained media when it exists.
        """
        if not self.owner_active(owner):
            raise LinkError(401, guest_messages.ACCESS_REMOVED)
        with self._lock:
            if self._closed:
                raise LinkError(503, "The room is shutting down.")
            if self._journal_error:
                raise LinkError(503, "The SmoothCast computer could not save the download. Try again shortly.")
            job = self._jobs.get(job_id) if isinstance(job_id, str) else None
            if job is None or (job.owner != owner and not _adoptable(job)
                               and not self._shared_failed(job) and not self._orphaned(job)):
                raise LinkError(404, "That download is not available to retry.")
            if job.stage == "blocked":  # the same row: it starts now, or when the worker is ready
                if not self._owner_enabled(job.source.kind):
                    raise LinkError(503, guest_messages.LINK_DOWNLOADS_UNAVAILABLE)
                self._join_blocked(owner, job)
                return job.id
            if job.stage not in {"failed", "cancelled"}:
                raise LinkError(409, "Only a failed or cancelled download can be retried.")
            if not self.capabilities().get(job.source.kind):
                raise LinkError(503, guest_messages.LINK_DOWNLOADS_UNAVAILABLE)
            # A stale retry click must not requeue a successfully superseding attempt.
            if job.stage == "failed":
                latest = next(j for j in reversed(self._jobs.values()) if j.source == job.source)
                if latest.id != job.id:
                    return latest.id
            return self._enqueue(owner, job.source, job.request or "retry-" + job.id)

    def _join_blocked(self, owner: str, job: _Job) -> None:
        """Caller holds _lock. An explicit request for a blocked row; adopt it if its owner is gone."""
        if self._orphaned(job):
            self._change(job, owner=owner, error=BLOCKED_MESSAGE)
        if self._start_blocked():
            self._watch_blocked()

    @update_admission.shared.wrap(_update_draining)
    def remove_failed(self, owner: str, job_id: object, *, host: bool = False) -> None:
        """Forget a failed receipt only; never touch files or accepted queue entries."""
        if not self.owner_active(owner):
            raise LinkError(401, guest_messages.ACCESS_REMOVED)
        with self._lock:
            if self._closed or self._journal_error:
                raise LinkError(503, "The room cannot save download changes. Try again shortly.")
            job = self._jobs.get(job_id) if isinstance(job_id, str) else None
            if job is None or (job.owner != owner and not (host and not job.owner)
                               and not self._shared_failed(job) and not self._orphaned(job)):
                raise LinkError(404, "That download is not available.")
            if job.stage != "failed" and not self._orphaned(job):
                raise LinkError(409, "Only a failed download can be removed here.")
            previous_jobs = self._jobs.copy()
            previous_requests = self._requests.copy()
            # Receipts are insertion-ordered; dismiss this failed attempt and
            # its older failed predecessors, but never a newer attempt or
            # a receipt recording successful/uncertain delivery.
            dismissed = {job.id}
            for prior in self._jobs.values():
                if prior.source == job.source and prior.stage == "failed":
                    dismissed.add(prior.id)
                if prior.id == job.id:
                    break
            for ident in dismissed:
                del self._jobs[ident]
            for key, value in tuple(self._requests.items()):
                if value in dismissed:
                    del self._requests[key]
            if not self._save():
                self._jobs, self._requests = previous_jobs, previous_requests
                raise LinkError(503, "The failed download could not be removed. Try again shortly.")
            self._revision += 1

    def submit_speculative(self, owner: str, value: object, byte_cap: int) -> str | None:
        """Prefetch *value* only while the room is wholly idle; None when it is not.

        One speculative job at most, never queued to Up Next, and a user job
        cancels it (see _enqueue), so it can neither preempt nor delay user work.
        """
        source = parse_link(value)
        if type(byte_cap) is not int or not 0 < byte_cap <= MAX_BYTES:
            raise LinkError(400, "Prefetch byte cap is invalid.")
        if not self.owner_active(owner):
            raise LinkError(401, guest_messages.ACCESS_REMOVED)
        with self._lock:
            if self._closed or self._journal_error or not self.capabilities().get(source.kind):
                return None
            if self._working() or any(j.stage == "blocked" and j.source == source
                                      for j in self._jobs.values()):
                return None  # any live job (user or speculative) occupies the single lane
            return self._enqueue(owner, source, secrets.token_hex(12),
                                 speculative=True, byte_cap=byte_cap)

    def cancel_speculative(self) -> int:
        """Cancel speculative jobs only; user jobs are never touched."""
        with self._lock:
            return self._cancel_speculative()

    def _cancel_speculative(self) -> int:
        count = 0
        for job in self._jobs.values():
            if job.speculative and job.stage not in TERMINAL and job.stage != "queueing":
                job.cancel.set()
                count += 1
                if job.stage == "pending":
                    self._change(job, stage="cancelled", error=guest_messages.DOWNLOAD_CANCELLED)
        if count:
            self._save()
        return count

    def _enqueue(self, owner: str, source: Source, request: str, *,
                 speculative: bool = False, byte_cap: int | None = None,
                 cast: dict | None = None, blocked: bool = False) -> str:
        """Caller holds _lock: create or join the one attempt for *source*."""
        same = [j for j in self._jobs.values() if j.source == source]
        for job in same:
            if job.stage not in {"failed", "cancelled", "ready", "delivery_uncertain"}:
                if job.speculative and not speculative:
                    job.speculative = False  # a user wants it: promote, keep the transfer
                    self._revision += 1
                if job.stage == "blocked":
                    self._join_blocked(owner, job)
                if job.stage != "blocked":
                    job.cast = cast or job.cast  # "Cast now" on a download already in flight
                self._remember_request(owner, request, job.id)
                return job.id  # still working: one external download per source
        retained = next((j for j in reversed(same) if j.stage == "ready" and j.digest), None)
        if retained is None:
            for job in same:
                if job.stage not in {"failed", "cancelled"}:
                    self._remember_request(owner, request, job.id)
                    return job.id
        if not speculative:
            self._cancel_speculative()  # user work always outranks prefetch
        # Blocked rows have their own allowance: they must not hold up a source that works.
        if sum(j.stage not in TERMINAL and not j.speculative and (j.stage == "blocked") is blocked
               for j in self._jobs.values()) >= MAX_PENDING:
            raise LinkError(429, "The download queue is full. Try again when one of the current downloads finishes.")
        previous_jobs = self._jobs.copy()
        previous_requests = self._requests.copy()
        history = getattr(self._journal, "history", [])  # optional listing data
        previous_history = list(history)
        while len(self._jobs) >= MAX_RECORDS:
            # Never forget an ambiguous dispatch merely to free a slot.
            expired = next((j for j in self._jobs.values()
                            if j.stage in TERMINAL - {"delivery_uncertain"}), None)
            if expired is None:
                raise LinkError(429, "The download queue is full.")
            self._jobs.pop(expired.id)
            if (expired.source.kind == "magnet" and expired.stage == "ready"
                    and expired.size and not expired.speculative):
                home = expired.home or expired.id
                history[:] = [row for row in history if row["home"] != home][1 - MAX_CACHE_DIRECTORIES:]
                history.append({"id": expired.id, "identity": expired.source.identity,
                                "size": expired.size, "home": home})
            for key, value in tuple(self._requests.items()):
                if value == expired.id:
                    self._requests.pop(key)
        job = _Job(secrets.token_hex(12), owner, request, source, title=source.label,
                   speculative=speculative, byte_cap=byte_cap, cast=cast)
        if blocked:  # no "Cast now": it would reach the TV at some unexpected later time
            job.stage, job.error, job.cast = "blocked", BLOCKED_MESSAGE, None
        if source.kind == "magnet":
            # Advisory display facts only: never trust them for worker admission,
            # file selection, progress denominators or playback eligibility.
            row = _MAGNET_CACHE.lookup(source.identity)
            if row:
                job.title = _display_title(_search_label(row.get("title"), 120), source)
                size = row.get("size")
                if type(size) is int and 0 < size <= MAX_BYTES:
                    job.catalogue_size = size
                seeds, at = row.get("seeders"), row.get("seeders_observed_at")
                if (row.get("seed_provenance") == "observed"
                        and type(seeds) is int and 0 <= seeds <= 2**31 - 1
                        and type(at) in (int, float) and 0 < at <= time.time()):
                    job.search_seeds, job.search_seeds_at = seeds, at
        if retained is not None:  # deliberate re-queue: no second download (#590)
            job.size, job.digest = retained.size, retained.digest
            job.home = retained.home or retained.id
        self._jobs[job.id] = job
        self._remember_request(owner, request, job.id)
        if not self._save():
            self._jobs, self._requests = previous_jobs, previous_requests
            history[:] = previous_history
            raise LinkError(503, "The download could not be recorded, so nothing was downloaded. Try again shortly.")
        self._revision += 1
        if blocked:
            self._watch_blocked()
        elif self._worker is None:
            self._start_worker(job)
        return job.id

    def _start_worker(self, job: _Job) -> None:
        """Start the single room worker in an owned cancellation scope.

        Caller holds ``_lock`` so a newly scheduled worker cannot observe a
        partially published worker handle or queue row.
        """
        runtime = task_runtime.shared()
        scope = runtime.scope()
        self._worker_scope = scope
        self._worker_started = False

        def run(owner_scope: task_runtime.Scope) -> None:
            with self._lock:
                if self._closed or owner_scope.cancelled:
                    if self._worker_scope is owner_scope:
                        self._worker = None
                        self._worker_scope = None
                        self._worker_started = False
                        if self._closed:
                            self._release_journal()
                    return
                self._worker_started = True
            try:
                self._work(owner_scope)
            finally:
                with self._lock:
                    if self._worker is threading.current_thread():
                        self._worker = None
                        self._worker_scope = None
                        self._worker_started = False
                        if self._closed:
                            self._release_journal()

        try:
            worker = runtime.spawn_daemon(
                "room-link-acquisition", scope, run,
                thread_name="room-link-acquisition",
            )
        except Exception:  # noqa: BLE001 - any daemon spawn failure marks the worker unavailable
            worker = None
        if worker is None:
            scope.cancel()
            self._worker_scope = None
            self._worker_started = False
            self._change(job, stage="failed", error="The room worker could not start.")
            self._save()
            return
        self._worker = worker

    def _remember_request(self, owner, request, job_id):
        # Keep bounded replay aliases even when another guest originally
        # submitted the canonical source.
        key = (owner, request)
        self._requests[key] = job_id
        self._requests.move_to_end(key)
        while len(self._requests) > 256:
            self._requests.popitem(last=False)

    def _change(self, job, **values):
        with self._lock:
            for key, value in values.items():
                setattr(job, key, value)
            if job.stage in TERMINAL and not job.ended_at:
                job.ended_at = time.monotonic()   # freezes the elapsed timer
            self._revision += 1

    def arriving(self, job_id: str) -> ArrivingFile | None:
        """The verified reader of a job that is downloading now; closed once the download ends."""
        with self._lock:
            return self._arriving.get(job_id)

    def _arrive(self, job, payload: Path, media: TorrentMedia):
        try:
            reader = ArrivingFile(
                payload / media.relative, size=media.size, offset=media.offset,
                torrent_size=media.total_length, piece_length=media.piece_length,
                piece_hashes=media.piece_hashes,
                neighbours=[(payload / path, start, size)
                            for path, start, size in media.files if path != media.relative],
                # An Event only: this runs under the reader's lock. Cancel, revoke and close set it.
                cancelled=job.cancel.is_set)
        except ValueError:
            return  # no early reads for this geometry; the download itself carries on
        with self._lock:
            self._arriving[job.id] = reader

    def _end_arrival(self, job):
        with self._lock:
            reader = self._arriving.pop(job.id, None)
        if reader is not None:
            reader.close()

    def _frontier(self, job, playable, tail_ready):
        reader = self.arriving(job.id)
        if reader is not None:
            reader.refresh()  # hashes outside the job lock
        if type(playable) is not int or not 0 <= playable <= MAX_BYTES or type(tail_ready) is not bool:
            return
        with self._lock:
            if (job.playable, job.tail_ready) != (playable, tail_ready):
                self._change(job, playable=playable, tail_ready=tail_ready)

    def _early_duration(self, job, seconds):
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or not 0 < seconds <= MAX_SECONDS * 48:
            return
        with self._lock:
            if (not self._closed and self._jobs.get(job.id) is job and job.stage == "downloading"
                    and not job.cancel.is_set() and job.container_duration != seconds):
                self._change(job, container_duration=float(seconds))

    def _progress(self, job, received, total):
        if type(received) is not int or not 0 <= received <= MAX_BYTES:
            return
        total = total if type(total) is int and received <= total <= MAX_BYTES and total else None
        with self._lock:
            now = time.monotonic()
            rate, at, base = job.rate, job.measured_at, job.measured_bytes
            if not at or received < base:       # first sample of a stage, or the source restarted
                rate, at, base = None, now, received
            elif now - at >= RATE_WINDOW_SECONDS:
                # Windowed, then smoothed: frequent progress lines must not starve the measurement.
                instant = (received - base) / (now - at)
                rate = int(instant if rate is None else RATE_SMOOTHING * instant + (1 - RATE_SMOOTHING) * rate)
                at, base = now, received
            self._change(job, received=received, total=total, rate=rate, measured_at=at, measured_bytes=base)

    def _work(self, scope: task_runtime.Scope):
        while not scope.cancelled:
            with self._lock:
                job = next((j for j in self._jobs.values() if j.stage == "pending"), None)
                if job is None or self._closed or self._journal_error:
                    scope.cancel()
                    if self._worker is threading.current_thread():
                        self._worker = None
                        self._worker_scope = None
                        self._worker_started = False
                    if self._closed:
                        self._release_journal()
                    return
                self._change(job, stage="resolving")
                if not self._save():
                    self._change(job, stage="failed", error="Acquisition receipt could not be saved.")
                    continue
            directory = self.root / (job.home or job.id)
            delivered = False
            outcome: dict | None = None
            reused: Path | None = None
            same: Callable[[], None] | None = None

            def cancelled(job=job):
                return (scope.cancelled or job.cancel.is_set()
                        or not self.owner_active(job.owner))

            def stage(value, job=job):
                if cancelled():
                    raise LinkError(409, guest_messages.DOWNLOAD_CANCELLED)
                if value != "downloading":
                    self._end_arrival(job)  # before the file is checked, delivered or removed
                self._change(job, stage=value, received=None, total=None, rate=None, measured_at=0.0)

            try:
                if cancelled():
                    raise LinkError(409, guest_messages.DOWNLOAD_CANCELLED)
                if job.home:
                    reused = self._verified_retained(job, directory, cancelled)
                if reused is not None:
                    path = reused
                else:
                    if job.home:  # retained file failed verification: acquire afresh
                        self._change(job, size=0, digest="", home="")
                        directory = self.root / job.id
                    _reserve_cache_capacity(self.root)
                    directory.mkdir(mode=0o700)
                    same = _same_folder(directory)
                    extra = ({"frontier": lambda n, tail, job=job: self._frontier(job, n, tail)}
                             if getattr(self.provider, "supports_frontier", False) is True else {})
                    if job.byte_cap is not None:
                        extra["byte_cap"] = job.byte_cap
                    if getattr(self.provider, "supports_early_metadata", False) is True:
                        extra["metadata"] = lambda seconds, job=job: self._early_duration(job, seconds)
                    if getattr(self.provider, "supports_arrival", False) is True:
                        extra["arrival"] = lambda payload, media, job=job: self._arrive(job, payload, media)
                    path = self.provider.acquire(job.source, directory, stage,
                                                 lambda n, total, job=job: self._progress(job, n, total), cancelled, **extra)
                    same()
                    path = _safe_media(directory, Path(path))
                    stage("verifying")
                    self._change(job, size=path.stat().st_size, digest=_sha256(path, cancelled))
                # Crossing the queue-delivery boundary and accepting cancel
                # are mutually exclusive. The queue authority checks the
                # owner's live session again when it receives the request.
                with self._lock:
                    if cancelled() or self._closed:
                        raise LinkError(409, guest_messages.DOWNLOAD_CANCELLED)
                    if self._journal_error:
                        raise LinkError(503, "The SmoothCast computer could not save the download. Try again shortly.")
                    title = "".join(c for c in path.name if c.isprintable())[:120]
                    title = title.replace(job.source.identity, "[source]") or job.source.label
                    self._change(job, stage="queueing", title=title,
                                 received=path.stat().st_size, total=path.stat().st_size, rate=None)
                    # Durable intent precedes the irreversible queue call.
                    if not self._save():
                        raise LinkError(503, "Queue delivery receipt could not be saved.")
                    delivered = True
                    intent = job.cast
                # Keep the file if a dispatch may have happened. A lost
                # response must not remove media already in the queue.
                if not job.speculative:  # prefetch only retains the verified file
                    self.deliver(job.owner, path, **({"cast": intent} if intent else {}))
                with self._lock:
                    self._change(job, stage="ready")
                    if not self._save():
                        self._change(job, stage="delivery_uncertain",
                                     error="Queue accepted media but its receipt could not be saved. Check Up Next.")
            except LinkError as exc:
                if delivered:
                    error_log.log(error_log.site_tag("link_delivery") + "Link download queue delivery failed",
                                  exc_info=True, code="runtime.background_job_failed")
                outcome = dict(stage="cancelled" if cancelled() and not delivered else
                               "delivery_uncertain" if delivered else "failed", error=exc.message, rate=None)
            except Exception:  # noqa: BLE001 - unknown failure resolves to a delivery-aware outcome
                error_log.log(error_log.site_tag("link_delivery" if delivered else "link_download")
                              + ("Link download queue delivery failed" if delivered
                                 else "Link download failed unexpectedly"), exc_info=True,
                              code="runtime.background_job_failed")
                outcome = dict(stage="delivery_uncertain" if delivered else
                               "cancelled" if cancelled() else "failed",
                               error="Queue delivery not confirmed; check Up Next." if delivered else
                               "Acquisition could not finish on this host.", rate=None)
            finally:
                self._end_arrival(job)
                if not delivered and reused is None and not job.home:
                    _remove_staging(directory, same)
                # Publish a terminal failure only once staging is gone and the
                # journal holds it, so no reader sees "failed" before it is durable.
                with self._lock:
                    if outcome:
                        if job.interrupted and outcome.get("stage") == "cancelled":
                            outcome["error"] = INTERRUPTED_MESSAGE
                        self._change(job, **outcome)
                    if job.stage != "ready":
                        self._save()

    def _verified_retained(self, job, directory: Path, cancelled) -> Path | None:
        """The previously acquired file, found by size and content hash."""
        try:
            candidates = []
            for index, (folder, _dirs, names) in enumerate(os.walk(directory)):
                if index > MAX_FILES:
                    break
                candidates += [Path(folder) / name for name in names]
            for path in candidates[:MAX_FILES]:
                try:
                    _safe_media(directory, path)
                    if path.stat().st_size == job.size and _sha256(path, cancelled) == job.digest:
                        return path
                except LinkError:
                    if cancelled():
                        raise
        except OSError:
            pass
        return None

    def retained(self) -> dict[str, tuple[str, int]]:
        """Finished magnets still on this computer: id -> (file name, size). Stat only.

        Read from disk so the journal stays free of names. A ``ready`` job that is
        absent here has lost its file. Oldest first, evicted receipts included.
        """
        with self._lock:
            done = [(row["id"], row["home"], row["size"], Source("magnet", row["identity"]))
                    for row in getattr(self._journal, "history", [])]
            done += [(j.id, j.home or j.id, j.size, j.source) for j in self._jobs.values()
                     if j.source.kind == "magnet" and j.stage in {"ready", "delivery_uncertain"}]
        found = {}
        for ident, home, size, source in done:
            try:
                for index, (folder, _dirs, names) in enumerate(os.walk(self.root / home)):
                    if index > MAX_FILES or ident in found:
                        break
                    for name in sorted(names)[:MAX_FILES]:
                        path = Path(folder) / name
                        info = path.lstat()
                        if (stat.S_ISREG(info.st_mode) and path.suffix.lower() in MEDIA_SUFFIXES
                                and info.st_size > 0 and size in (0, info.st_size)):
                            title = "".join(c for c in name if c.isprintable())[:120]
                            found[ident] = (_display_title(title, source), info.st_size)
                            break
            except OSError:
                pass  # unreadable counts as gone
        return found

    def watch_url(self, owner: str, job_id: object) -> str:
        """Explicit official-player handoff; never reveal sources in room snapshots."""
        if not self.owner_active(owner):
            raise LinkError(401, guest_messages.ACCESS_REMOVED)
        with self._lock:
            job = self._jobs.get(job_id) if isinstance(job_id, str) else None
            if (self._closed or job is None or job.stage != "failed"
                    or job.source.kind != "youtube" or not VIDEO_ID.fullmatch(job.source.identity)):
                raise LinkError(404, "That YouTube playback link is no longer available.")
            latest = next(j for j in reversed(self._jobs.values()) if j.source == job.source)
            if latest.id != job.id:
                raise LinkError(404, "That YouTube playback link is no longer available.")
            return job.source.url

    def snapshot(self, owner=None, *, host: bool = False):
        # Checked outside _lock: the session authority has its own lock.
        adopter = isinstance(owner, str) and bool(owner) and bool(self.owner_active(owner))
        with self._lock:
            waiting = [j for j in self._jobs.values() if j.stage == "blocked"]
        orphans = {j.id for j in waiting if self._orphaned(j)}
        with self._lock:
            latest_by_source = {j.source: j.id for j in self._jobs.values()}
            return [{"id": j.id, "kind": j.source.kind, "title": j.title, "stage": j.stage,
                     "superseded": j.stage == "failed" and latest_by_source[j.source] != j.id,
                     "received": j.received, "total": j.total, "rate": j.rate,
                     "error": BLOCKED_ORPHAN_MESSAGE if j.stage == "blocked" and j.id in orphans else j.error,
                     "elapsed": (None if j.stage == "blocked" or j.stage in TERMINAL and not j.ended_at
                                 else round((j.ended_at or time.monotonic()) - j.started_at, 1)),
                     "playable": j.playable, "tail_ready": j.tail_ready,
                     "container_duration": j.container_duration,
                     "catalogue_size": j.catalogue_size, "search_seeds": j.search_seeds,
                     "search_seeds_at": j.search_seeds_at,
                     "speculative": j.speculative, "executor": "room host", "interrupted": j.interrupted and j.stage == "cancelled",
                     "cancelling": j.cancel.is_set() and j.stage not in TERMINAL,
                     "can_cancel": adopter and bool(j.owner) and j.owner == owner and j.stage not in TERMINAL | {"queueing"},
                     "can_retry": adopter and ((j.owner == owner and j.stage in {"failed", "cancelled"})
                                               or _adoptable(j) or self._shared_failed(j)
                                               or j.id in orphans),
                     "can_remove": adopter and (self._shared_failed(j) or j.id in orphans),
                     "can_watch": adopter and not self._closed and j.stage == "failed"
                     and j.source.kind == "youtube" and latest_by_source[j.source] == j.id}
                    for j in self._jobs.values()]

    def receipt_message(self, job_id: str, accepted: str) -> str:
        """*accepted*, or the plain truth for a row that is still waiting for a worker."""
        with self._lock:
            job = self._jobs.get(job_id)
            return ("Saved in Up Next. " + job.error) if job is not None and job.stage == "blocked" else accepted

    def revision(self):
        with self._lock:
            return self._revision

    def cancel(self, owner, job_id):
        if not self.owner_active(owner):
            raise LinkError(401, guest_messages.ACCESS_REMOVED)
        with self._lock:
            job = self._jobs.get(job_id) if isinstance(job_id, str) else None
            if job is None or job.owner != owner:
                raise LinkError(404, "That download is not available.")
            if job.stage == "cancelled":
                return  # A repeated Cancel (double click, second tab) is a no-op, not an error.
            if job.stage in TERMINAL or job.stage == "queueing":
                raise LinkError(409, "That download has already finished or is already in Up Next.")
            job.cancel.set()
            if job.stage in {"pending", "blocked"}:
                self._change(job, stage="cancelled", error=guest_messages.DOWNLOAD_CANCELLED)
                self._save()

    def revoke(self, owners):
        with self._lock:
            for job in self._jobs.values():
                if job.owner in owners and job.stage not in TERMINAL and job.stage != "queueing":
                    job.cancel.set()
                    if job.stage in {"pending", "blocked"}:
                        self._change(job, stage="cancelled", error=guest_messages.ACCESS_REMOVED)
            self._save()

    def close(self, *, wait: float = 0.0) -> None:
        """Stop everything. ``wait``: seconds a running download may take to clear up, for a process about to exit."""
        with self._lock:
            self._closed = True
            if self._worker_scope is not None:
                self._worker_scope.cancel()
            if self._blocked_scope is not None:
                self._blocked_scope.cancel()
            for job in self._jobs.values():
                if job.stage not in TERMINAL | {"queueing", "blocked"}:  # blocked rows are kept
                    # A user's Cancel or a revoke already set the event: those stay plain cancels.
                    # So did an earlier close(): the daemon closes the room's links, then its server.
                    job.interrupted = job.interrupted or not job.cancel.is_set()
                    job.cancel.set()
                    if job.stage == "pending":
                        self._change(job, stage="cancelled",
                                     **({"error": INTERRUPTED_MESSAGE} if job.interrupted else {}))
            self._save()
            if self._worker is None or not self._worker_started:
                self._worker = None
                self._worker_scope = None
                self._worker_started = False
                self._release_journal()
            worker = self._worker
        if wait and worker is not None:
            worker.join(wait)  # it ends the tool, records why it stopped and removes the part-file


def peer_engine_preflight(provider) -> str:
    """Missing native engines must not replace a working HTTP-only launcher."""
    required = {"aria2c": provider.tools.get("magnet"),
                "curl": provider.search_curl, "ffprobe": provider.probe}
    missing = [name for name, path in required.items() if not path]
    if not missing:
        return ""
    packages = {"aria2c": "aria2", "curl": "curl", "ffprobe": "ffmpeg"}
    return ("BitTorrent setup needs: " + ", ".join(missing)
            + ". Install native packages " + ", ".join(packages[name] for name in missing)
            + " on the SmoothCast host, then retry. Existing isolation is unchanged.")


def diagnostics_main(argv=None) -> int:
    """Explicit local executable probes. Does not start the sandbox or download."""
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Check local link acquisition prerequisites")
    parser.add_argument("--tools-only", action="store_true",
                        help="Check engine binaries without requiring an isolation launcher")
    parser.add_argument("--qualify", action="store_true",
                        help="Attack-test the configured launcher (IPv4/IPv6 loopback, LAN, "
                             "cloud metadata, home, leftover processes); saves the result for "
                             "this launcher and its working engine files")
    setup = parser.add_mutually_exclusive_group()
    setup.add_argument("--setup", action="store_true",
                       help="Install the reference launcher wrapper and attack-test it")
    setup.add_argument("--setup-peer", action="store_true",
                       help="Explicitly select the Linux rootless peer launcher and attack-test it")
    setup.add_argument("--setup-http", action="store_true",
                       help="Explicitly return to the HTTP-only reference launcher")
    args = parser.parse_args(argv)
    setup_note = None
    if args.setup or args.setup_peer or args.setup_http:
        import link_provision
        import link_ubuntu_limit
        if (args.setup_peer or args.setup_http) and os.environ.get("SMOOTHCAST_LINK_SANDBOX"):
            print(json.dumps({"setup": "custom_launcher_configured",
                              "repair": "Remove the explicit launcher override before selecting a bundled launcher."}))
            return 1
        if not (link_provision.unsupported_platform() or link_ubuntu_limit.namespace_block()):
            try:
                link_tools.fetch_missing(link_tools.OWN if args.setup_peer else ("bwrap",))
            except link_tools.FetchError as exc:
                print(json.dumps({"setup": "missing_peer_engines", "repair": str(exc)}, indent=2))
                return 1
        if args.setup_peer and not (link_provision.magnets_unsupported() or link_ubuntu_limit.namespace_block()):
            missing = peer_engine_preflight(CommandProvider())
            if missing:
                print(json.dumps({"setup": "missing_peer_engines", "repair": missing}, indent=2))
                return 1
        if args.setup_peer or args.setup_http:
            import link_auto
            link_auto.choose_http(args.setup_http)
            ok, setup_note = link_provision.install(peer=args.setup_peer)
        else:
            ok, setup_note = link_provision.install()
        if not ok:
            print(json.dumps({"setup": "unsupported_or_failed", "repair": setup_note}, indent=2))
            return 1
        args.qualify = True
    provider = CommandProvider()
    tools = {}
    for name, executable, flag in (
            ("yt-dlp", provider.tools["youtube"], "--version"),
            ("aria2c", provider.tools["magnet"], "--version"),
            ("ffprobe", provider.probe, "-version"),
            ("curl", provider.search_curl, "--version")):
        if executable is None:
            tools[name] = "missing"
            continue
        try:
            result = subprocess.run([executable, flag], stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    timeout=5, check=False)
            tools[name] = "executable" if result.returncode == 0 else "probe_failed"
        except subprocess.TimeoutExpired:
            tools[name] = "probe_timed_out"
        except OSError:
            tools[name] = "probe_failed"
    ready = all(status == "executable" for status in tools.values())
    # Execute each engine *through* the launcher: a launcher that blocks
    # everything, or refuses an engine (the reference launcher refuses aria2c),
    # would pass an isolation-only probe yet could never download.
    engines = {}
    observed_engines = {}
    import link_sandbox_probe
    if provider.launcher:
        # An isolation launcher treats cwd as its writable staging area.
        with tempfile.TemporaryDirectory(prefix="smoothcast-engine-check-") as staging:
            for name, executable, flag in (
                    ("yt-dlp", provider.tools["youtube"], "--version"),
                    ("aria2c", provider.tools["magnet"], "--version"),
                    ("ffprobe", provider.probe, "-version"),
                    ("curl", provider.search_curl, "--version")):
                if executable is None:
                    engines[name] = "missing"
                    continue
                before = link_sandbox_probe._identity(executable)
                try:
                    result = subprocess.run([provider.launcher, executable, flag],
                                            cwd=staging, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL, timeout=10, check=False)
                    after = link_sandbox_probe._identity(executable)
                    if result.returncode == 0 and before is not None and before == after:
                        engines[name] = "executable"
                        observed_engines[name] = before
                    elif result.returncode == 0:
                        engines[name] = "changed_during_probe"
                    else:
                        engines[name] = "launcher_refused"
                except subprocess.TimeoutExpired:
                    engines[name] = "probe_timed_out"
                except OSError:
                    engines[name] = "probe_failed"
    qualification = None
    qualification_saved = False
    if args.qualify:
        qualification = link_sandbox_probe.qualify(provider.launcher)
        if provider.launcher:
            engine_paths = {name: executable for name, executable in
                            (("yt-dlp", provider.tools["youtube"]),
                             ("aria2c", provider.tools["magnet"]),
                             ("ffprobe", provider.probe),
                             ("curl", provider.search_curl))
                            if executable and engines.get(name) == "executable"}
            qualification_saved = link_sandbox_probe.save(
                provider.launcher, qualification, engine_paths,
                {name: observed_engines[name] for name in engine_paths})
    report = {
        **({"setup_launcher": setup_note} if setup_note else {}),
        "tools": tools,
        "launcher_configured": bool(provider.launcher),
        **({"engines_via_launcher": engines} if provider.launcher else {}),
        "isolation_verified": bool(qualification.verified) if qualification else any(
            provider._isolation_verified(kind) for kind in ("youtube", "magnet")),
        **({"qualification_saved": qualification_saved} if args.qualify else {}),
        **({"isolation_checks": qualification.checks, "isolation_detail": qualification.detail}
           if qualification else {}),
        "javascript_runtime_present": {
            name: bool(shutil.which(name)) for name in ("deno", "node", "qjs")},
        "notes": [
            "No external media or live provider download was attempted.",
            "The YouTube engine may also need a compatible JavaScript runtime and local EJS package.",
            "Executable presence does not prove supported versions or functioning downloads.",
            "An owner-configured isolation launcher is required; use --qualify to attack-test it.",
            "An engine that does not run through the launcher (refused, timed out or failed) cannot acquire that kind.",
            "Enable providers in Preferences only after qualifying the isolated worker.",
        ],
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    if qualification is not None and not qualification.verified:
        return 1
    if args.qualify and provider.launcher and not qualification_saved:
        return 1
    if args.setup_peer:
        return 0 if provider._isolation_verified("magnet") else 1
    return 0 if ready and (args.tools_only or provider.launcher) else 1


if __name__ == "__main__":
    raise SystemExit(diagnostics_main())
