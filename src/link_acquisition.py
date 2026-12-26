"""Bounded, host-authorised acquisition of single-video and BitTorrent links.

The guest supplies a canonical media identity, never a command, tracker,
webseed, path or credentials. External tools run only through an explicitly
configured host sandbox launcher. This is the room-host executor; remote
mesh scheduling and persistent cross-node job leases are separate concerns.
"""
from __future__ import annotations

import base64
from collections import OrderedDict
from concurrent.futures import FIRST_COMPLETED, wait
from dataclasses import dataclass, field
import error_log
import find_query
import find_schema
import find_classify
import find_seasons
import guest_messages
import youtube_captions
import hashlib
import json
import math
import os
from pathlib import Path
import paths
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
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from typing import Callable
import media_tools
import find_extras
import magnet_provider_defs
import magnet_sources
import magnet_catalogue
import magnet_harvest
import stremio_addons
import torznab_enrollment
import torznab_search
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
MAX_BYTES = 2 * 1024**3
FREE_RESERVE = 512 * 1024**2
MAX_FILES = 128
MAX_PENDING = 4
MAX_RECORDS = 24
MAX_CACHE_BYTES = 8 * 1024**3
MAX_CACHE_DIRECTORIES = 128
MAX_SECONDS = 1800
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
# A continuation pass holds that slot without anybody waiting on it, so a new
# search asks it to finish early instead of being refused.
_SLOT_HELD_BY_CONTINUATION = threading.Event()
_SEARCH_WAITING = threading.Event()
SEARCH_YIELD_SECONDS = 6  # one sandboxed fetch; stays inside the mesh bridge's bound


def search_seconds(depth: int) -> int:
    """A deeper YouTube walk fetches more continuation pages, so it gets longer."""
    return SEARCH_SECONDS + max(0, depth - 100) // 10


def page_seconds(offset: int) -> int:
    """Longest walk a page may need, for callers that wait on another host."""
    return search_seconds(SEARCH_MAX_ROWS if offset else 0)


def search_waiting() -> bool:
    return _SEARCH_WAITING.is_set()


def _take_search_slot(continuation: bool, cancelled=lambda: False) -> None:
    taken = _MAGNET_SEARCH_SLOT.acquire(blocking=False)
    if not taken and not continuation and _SLOT_HELD_BY_CONTINUATION.is_set():
        _SEARCH_WAITING.set()
        try:
            until = time.monotonic() + SEARCH_YIELD_SECONDS
            while not taken and not cancelled() and time.monotonic() < until:
                taken = _MAGNET_SEARCH_SLOT.acquire(timeout=0.1)
        finally:
            _SEARCH_WAITING.clear()
    if not taken:
        raise LinkError(429, "Magnet search is busy. Try again shortly.")
    if continuation:
        _SLOT_HELD_BY_CONTINUATION.set()
    else:
        _SLOT_HELD_BY_CONTINUATION.clear()


def _release_search_slot() -> None:
    _SLOT_HELD_BY_CONTINUATION.clear()
    _MAGNET_SEARCH_SLOT.release()


_MAGNET_CACHE = magnet_cache.Cache()
# Live length resolution has its own bounded capacity; guest discovery cannot
# starve the current playback metadata. All existing isolation gates still apply.
_DURATION_SLOT = threading.BoundedSemaphore(1)
# Title metadata must not queue behind slow exact-video subprocesses. Two
# title slots let a new observation overtake one superseded request.
_TITLE_DURATION_SLOT = threading.BoundedSemaphore(2)


class LinkError(ValueError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class OversizedResponse(LinkError):
    """The answer is over our own byte limit: ask for less; the source is not down."""

    def __init__(self, message: str):
        super().__init__(502, message)


class MagnetSearchResults(list):
    """List-compatible discovery rows with advisory, reviewed source coverage."""
    cursor: object = None          # where a "keep searching" pass stopped (magnet_harvest)
    refused: bool = False          # that pass stopped because the source kept refusing reads
    harvest: dict | None = None    # per-source state of an accumulated answer
    indexer_coverage: str | None = None  # optional private enrolment aggregate, no endpoint details

    def __init__(self, rows, unavailable_sources=(), partial_sources=()):
        super().__init__(rows)
        self.unavailable_sources = tuple(name for name in magnet_sources.ORIGINS
                                         if name in unavailable_sources)
        self.partial_sources = tuple(name for name in magnet_sources.ORIGINS
                                     if name in partial_sources)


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
        payload["title_matches"] = {
            row["id"]: max(
                find_query.title_identity_rank(query, row.get("title")),
                int(row.get("kind") == "show"
                    and find_seasons.possible_series_release(query, row.get("title"))))
            for row in results if isinstance(row, dict) and isinstance(row.get("id"), str)
        }
    if query is not None or kind is not None:
        coverage, found = {}, {row.get("id") for row in results if isinstance(row, dict)}
        classification, work, works = find_classify.classify_with_works(
            query, lookup, kind, coverage=coverage, vetted=[
                {"kind": "film", "title": title} for title, _, digest in _WEBTORRENT_FILMS if digest in found])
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
    if isinstance(results, MagnetSearchResults):
        if getattr(results, "harvest", None):
            payload["harvest"] = results.harvest
        if results.unavailable_sources:
            payload["unavailable_sources"] = list(results.unavailable_sources)
        if results.partial_sources:
            payload["partial_sources"] = list(results.partial_sources)
        if results.indexer_coverage is not None:
            payload["indexer_coverage"] = results.indexer_coverage
    return payload


def magnet_discovery_response(search, query, kind, lookup, cancelled):
    """An upstream outage must not hide independently identified work metadata."""
    if cancelled():
        raise LinkError(403, guest_messages.ACCESS_REMOVED)
    try:
        results = search()
    except LinkError as exc:
        if cancelled():
            raise LinkError(403, guest_messages.ACCESS_REMOVED) from exc
        if exc.status not in (429, 502, 503, 504):
            raise
        retained = []
        if isinstance(query, str) and 3 <= len(query.strip()) <= 200:
            policy = magnet_sources.Policy().read()
            if any(policy.get(name) for name in magnet_sources.ORIGINS):
                retained = magnet_catalogue.cached_results(_search_text(query), policy)
        if cancelled():
            raise LinkError(403, guest_messages.ACCESS_REMOVED) from exc
        payload = magnet_search_response(retained, query, kind, lookup)
        if cancelled():
            raise LinkError(403, guest_messages.ACCESS_REMOVED) from exc
        if not retained and "work" not in payload and not payload.get("works"):
            if exc.status == 429 or not payload.get("metadata_coverage"):
                raise
        payload["discovery_error"] = ("Showing previously verified magnet links. Live sources could not be refreshed."
                                      if retained else "Magnet discovery could not complete. Try again.")
        if exc.status == 429:
            payload["discovery_error"] += " Magnet search is busy; try again shortly."
        return payload
    if cancelled():
        raise LinkError(403, guest_messages.ACCESS_REMOVED)
    payload = magnet_search_response(results, query, kind, lookup)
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
            raise LinkError(413, "That torrent is larger than the 2 GiB download limit.")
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


# Documents are discovery-only: no download, extraction or playback is offered
# until a separate bounded path exists (#2070). These suffixes are never added
# to the playback allowlist and never inferred from untrusted filenames.
_DOCUMENT_SUFFIXES = (".epub", ".pdf", ".djvu", ".mobi", ".txt")


def _document_rank(relative: Path) -> int:
    return _DOCUMENT_SUFFIXES.index(relative.suffix.lower()) if relative.suffix.lower() in _DOCUMENT_SUFFIXES else -1


def inspect_document(data: bytes, identity: str) -> tuple[Path, int]:
    """Authenticate metadata; choose the preferred supported book document.

    Same path, size and duplicate-name validation as the playback selection,
    with a wider file bound because page scans may carry many files. Selecting
    a document here is not a claim that it can be downloaded or opened.
    """
    try:
        _, _, entries, _, _ = _parse_torrent(data, identity, max_files=ARCHIVE_TEXT_MAX_FILES)
        candidates = [(_document_rank(relative), size, neg_index, relative)
                      for size, neg_index, relative, _ in entries if size]
        candidates = [item for item in candidates if item[0] >= 0]
        if not candidates:
            raise LinkError(422, "Torrent contains no supported book document.")
        _, size, _, relative = min(candidates, key=lambda item: (item[0], -item[1], -item[2]))
        return relative, size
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


def _reserve_cache_capacity(root: Path) -> None:
    """Bound retained staging without deleting a possibly queued/playing file.

    One writer and one active job reserve their full maximum payload size.
    Count even old, unindexed job directories; eviction of a journal receipt
    never implies permission to unlink the corresponding media.
    """
    total = count = 0
    for directory in root.iterdir():
        if not JOB_ID.fullmatch(directory.name):
            continue
        count += 1
        metadata = directory.lstat()
        if not stat.S_ISDIR(metadata.st_mode) or count >= MAX_CACHE_DIRECTORIES:
            raise LinkError(507, "Acquisition cache requires owner review before more downloads.")
        total += _tree_bytes(directory)
        if total + MAX_BYTES > MAX_CACHE_BYTES:
            raise LinkError(507, "Acquisition cache is full. Existing media is preserved.")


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
        with tempfile.TemporaryDirectory(prefix="smoothcast-search-") as directory:
            with tempfile.TemporaryFile(dir=directory) as output:
                command = [launcher, executable, "--ignore-config", "--no-cache-dir",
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


ARCHIVE_CANDIDATE_LIMIT = 12
ARCHIVE_PAGE_SIZE = 30
ARCHIVE_MAX_PAGES = 3
ARCHIVE_METADATA_RESERVE = 7.0
ARCHIVE_RESULT_LIMIT = 8
# Copy-only reviewed book catalogue (Internet Archive texts, #7985): the same
# qualified origin and licence proof as the media lanes, with separate health,
# budget and result bounds. Documents are never offered for download here.
ARCHIVE_TEXT_MAX_PAGES = 2
ARCHIVE_TEXT_CANDIDATE_LIMIT = 8
ARCHIVE_TEXT_METADATA_RESERVE = 6.0
ARCHIVE_TEXT_RESULT_LIMIT = 8
ARCHIVE_TEXT_MAX_FILES = 512  # page scans may carry many files; copy-only scan
_ARCHIVE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}\Z")
_ARCHIVE_LICENSE = re.compile(
    r"https?://creativecommons\.org/(?:licenses/(?:by|by-sa)/[1-4]\.0(?:/[a-z]{2})?"
    r"|licenses/publicdomain|publicdomain/(?:zero|mark)/1\.0)/?\Z", re.I)


def _archive_field(value: object, limit: int = 512) -> str:
    """Bound multi-valued search fields before ranking or presentation."""
    values = value[:8] if isinstance(value, list) else [value]
    return " ".join(_search_label(part, limit) for part in values)[:limit]


def _needed_terms(count: int) -> int:
    """Query words a hit must match: one for short queries, all but one from three words up (#8145)."""
    return max(1, count - 1) if count >= 3 else 1


def _archive_page(raw: bytes) -> tuple[list, int | None]:
    """Read one bounded page; missing or malformed counts never trigger pagination."""
    if len(raw) > SEARCH_OUTPUT_LIMIT:
        raise OversizedResponse("Archive search returned too much data.")
    try:
        envelope = json.loads(raw)
        response = envelope["response"]
        rows = response["docs"]
    except (ValueError, KeyError, TypeError, RecursionError):
        raise LinkError(502, "Archive search returned invalid data.") from None
    if not isinstance(rows, list):
        raise LinkError(502, "Archive search returned invalid results.")
    count = response.get("numFound")
    count = count if type(count) is int and count >= 0 else None
    return rows[:ARCHIVE_PAGE_SIZE], count


def archive_candidates(raw: bytes, query: str) -> list[dict]:
    """Only explicit open/public-domain licence claims; popularity is downloads, not seeds."""
    rows, _ = _archive_page(raw)
    return _rank_archive_candidates(rows, query)


def _rank_archive_candidates(rows: list, query: str, limit: int = ARCHIVE_CANDIDATE_LIMIT) -> list[dict]:
    phrase = " ".join(re.findall(r"[^\W_]+", query.casefold()))
    terms = set(phrase.split())
    found = []
    seen = set()
    for row in rows[:ARCHIVE_PAGE_SIZE * ARCHIVE_MAX_PAGES]:
        if not isinstance(row, dict):
            continue
        ident, license_url = row.get("identifier"), row.get("licenseurl")
        # Advanced Search may represent a single metadata value as an array.
        if isinstance(license_url, list) and len(license_url) == 1:
            license_url = license_url[0]
        if (not isinstance(ident, str) or not _ARCHIVE_ID.fullmatch(ident)
                or ident in seen or not isinstance(license_url, str)
                or not _ARCHIVE_LICENSE.fullmatch(license_url)):
            continue
        title = _search_label(row.get("title"), 200)
        if not title:
            continue
        title_phrase = " ".join(re.findall(r"[^\W_]+", title.casefold()))
        creator = _archive_field(row.get("creator"), 160)
        context = " ".join((creator, _archive_field(row.get("subject")),
                            _archive_field(row.get("description"), 1024)))
        title_terms = set(title_phrase.split())
        context_terms = set(re.findall(r"[^\W_]+", context.casefold()))
        overlap = find_query.count_matches(terms, title_terms | context_terms)
        if overlap < _needed_terms(len(terms)):
            continue
        title_overlap = find_query.count_matches(terms, title_terms)
        exact_title_hits = len(terms & title_terms)
        # Select the best title candidates before spending the bounded torrent
        # metadata budget. Context-only hits remain useful for artist/subject
        # searches, but must not displace a matching title or edition.
        if phrase and title_phrase == phrase:
            title_rank = 4
        elif phrase and f" {phrase} " in f" {title_phrase} ":
            title_rank = 3
        elif title_overlap == len(terms):
            title_rank = 2
        elif title_overlap:
            title_rank = 1
        else:
            title_rank = 0
        kind = {"movies": "film", "audio": "music", "texts": "book"}.get(_archive_field(row.get("mediatype"), 16), "unknown")
        downloads = row.get("downloads")
        downloads = downloads if type(downloads) is int and 0 <= downloads <= 10**12 else 0
        seen.add(ident)
        found.append((title_rank, exact_title_hits, title_overlap, overlap, downloads, ident, {
            "archive_id": ident, "title": title, "license": license_url,
            "downloads": downloads, "creator": creator, "kind": kind,
        }))
    found.sort(key=lambda item: (-item[0], -item[1], -item[2], -item[3], -item[4], item[5]))
    return [item[6] for item in found[:limit]]


def archive_torrent_result(candidate: dict, data: bytes) -> dict:
    """Derive the exact v1 infohash and reuse the acquisition safety validator."""
    if len(data) > 2 * 1024**2:
        raise LinkError(422, "Archive torrent metadata is too large.")
    try:
        parser = _Bencode(data)
        parser.read()
        if parser.info is None or parser.pos != len(data):
            raise ValueError("missing info")
        digest = hashlib.sha1(parser.info).hexdigest()
    except (ValueError, TypeError, RecursionError, IndexError):
        raise LinkError(422, "Invalid Archive torrent metadata.") from None
    media = inspect_torrent(data, digest)
    return {**candidate, "id": digest, "size": media.size, "source": "Internet Archive",
            "format": media.relative.suffix[1:].upper(),  # the verified file the worker would take
            "seeders": None, "seed_provenance": "unknown"}


def archive_text_result(candidate: dict, data: bytes) -> dict:
    """A copy-only book magnet from authenticated public torrent metadata.

    Discovery only: Find can show and copy it, and nothing here authorises a
    download, extraction or playback action for the document.
    """
    if len(data) > 2 * 1024**2:
        raise LinkError(422, "Archive torrent metadata is too large.")
    try:
        parser = _Bencode(data)
        parser.read()
        if parser.info is None or parser.pos != len(data):
            raise ValueError("missing info")
        digest = hashlib.sha1(parser.info).hexdigest()
    except (ValueError, TypeError, RecursionError, IndexError):
        raise LinkError(422, "Invalid Archive torrent metadata.") from None
    relative, size = inspect_document(data, digest)
    return {**candidate, "id": digest, "size": size, "source": "Internet Archive books",
            "format": relative.suffix[1:].upper(), "seeders": None,
            "seed_provenance": "unknown", "discovery_only": True}


_CURL_REASONS = {6: "could not resolve archive.org", 7: "could not connect", 22: "archive.org refused the request",
                 35: "TLS handshake failed", 51: "TLS certificate check failed", 52: "empty reply",
                 56: "connection dropped", 60: "TLS certificate check failed", 126: "sandbox launcher cannot run curl",
                 127: "sandbox launcher or curl is missing"}


def _curl_reason(code: int) -> str:
    """A short cause for a failed sandboxed curl, so the host can tell DNS from a broken launcher (#8244)."""
    return _CURL_REASONS.get(code, f"curl exit {code}")


def _archive_fetch(launcher: str, curl: str, url: str, limit: int, cancelled,
                   deadline: float, *, user_agent: str | None = None, etag: str | None = None,
                   max_seconds: int = 6, redirects: int = 2) -> bytes:
    """Public HTTPS only (fixed or validated by the caller), through the qualified egress sandbox."""
    with tempfile.TemporaryDirectory(prefix="smoothcast-archive-") as directory:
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
                        raise LinkError(504, "Archive search timed out.")
                    if os.fstat(output.fileno()).st_size > limit:
                        raise OversizedResponse("Archive response exceeded its size limit.")
                    time.sleep(0.05)
                if cancelled():
                    raise LinkError(403, guest_messages.ACCESS_REMOVED)
                if process.returncode == 28:
                    raise LinkError(504, "Archive search timed out.")
                if process.returncode == 63:  # --max-filesize
                    raise OversizedResponse("Archive response exceeded its size limit.")
                if process.returncode:
                    raise LinkError(502, f"Archive source unavailable ({_curl_reason(process.returncode)}).")
                output.seek(0)
                data = output.read(limit + 1)
                if len(data) > limit:
                    raise OversizedResponse("Archive response exceeded its size limit.")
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


# Curated publisher-authorised films from https://webtorrent.io/free-torrents.
# Pin the published infohash; never trust a replacement torrent or its trackers.
_WEBTORRENT_FILMS = (
    ("Big Buck Bunny", "big-buck-bunny", "dd8255ecdc7ca55fb0bbf81323d87062db1f6d1c"),
    ("Cosmos Laundromat", "cosmos-laundromat", "c9e15763f722f23e98a29decdfae341b98d53056"),
    ("Sintel", "sintel", "08ada5a7a6183aae1e09d831df6748d566095a10"),
    ("Tears of Steel", "tears-of-steel", "209c8226b299b308beaf2b9cd3fb49212dbd13ec"),
)


def _publisher_title_matches(text: str, title: str) -> bool:
    """Match only reviewed titles; spelling relevance never establishes availability."""
    terms = set(re.findall(r"[^\W_]+", text.casefold()))
    if not terms:
        return False
    return (terms.issubset(set(re.findall(r"[^\W_]+", title.casefold())))
            or find_query.title_relevance_rank(text, title) > 0
            or find_query.title_identity_rank(text, title) > 0)


def _webtorrent_results(launcher: str, curl: str, text: str, cancelled,
                        deadline: float) -> list[dict]:
    results = []
    failure = None
    for title, slug, digest in _WEBTORRENT_FILMS:
        if not _publisher_title_matches(text, title):
            continue
        if cancelled():
            raise LinkError(403, guest_messages.ACCESS_REMOVED)
        if deadline - time.monotonic() < 1:
            failure = LinkError(504, "Open film metadata search timed out.")
            break
        try:
            raw = _archive_fetch(launcher, curl, f"https://webtorrent.io/torrents/{slug}.torrent",
                                 2 * 1024**2, cancelled, deadline)
            media = inspect_torrent(raw, digest)
        except LinkError as exc:
            if exc.status not in (413, 422, 502, 503, 504):
                raise
            failure = exc
            continue
        results.append({"id": digest, "title": title, "size": media.size,
                        "license": "https://creativecommons.org/licenses/by/3.0/",
                        "source": "WebTorrent · Blender Foundation", "kind": "film",
                        "format": media.relative.suffix[1:].upper(),
                        "seeders": None, "seed_provenance": "unknown"})
    if cancelled():
        raise LinkError(403, guest_messages.ACCESS_REMOVED)
    if not results and failure is not None:
        raise failure
    return MagnetSearchResults(results, partial_sources=("webtorrent",) if failure else ())


_WEBTORRENT_WARM_LOCK = threading.Lock()
_WEBTORRENT_WARM_NEXT = 0.0
_WEBTORRENT_WARM_CURSOR = 0
_WEBTORRENT_WARM_INTERVAL = 3600.0
_WEBTORRENT_OBSERVATION_MAX_AGE = 24 * 60 * 60


def _warm_reviewed_catalogue(launcher, curl, enabled) -> bool:
    """Prewarm pinned public publisher identities, not arbitrary search terms.

    One bounded maintenance job, separate from the foreground catalogue lane.
    No payload acquisition or tracker announcement is performed.
    """
    if not enabled() or not _WEBTORRENT_WARM_LOCK.acquire(blocking=False):
        return False
    if time.monotonic() < _WEBTORRENT_WARM_NEXT:
        _WEBTORRENT_WARM_LOCK.release()
        return False

    def run(scope):
        global _WEBTORRENT_WARM_NEXT, _WEBTORRENT_WARM_CURSOR
        _WEBTORRENT_WARM_NEXT = time.monotonic() + _WEBTORRENT_WARM_INTERVAL
        deadline = time.monotonic() + 16.0
        films = _WEBTORRENT_FILMS
        start = _WEBTORRENT_WARM_CURSOR
        for offset in range(len(films)):
            if scope.cancelled or not enabled() or time.monotonic() >= deadline:
                return
            index = (start + offset) % len(films)
            title, _slug, digest = films[index]
            fresh = magnet_catalogue.has_observation(
                "webtorrent", digest, max_age=_WEBTORRENT_OBSERVATION_MAX_AGE)
            if fresh is None:
                return
            # Resume after the last attempted identity on the next bounded sweep.
            # A slow or failing early publisher item must not starve later ones.
            _WEBTORRENT_WARM_CURSOR = (index + 1) % len(films)
            if fresh:
                continue
            try:
                rows = _webtorrent_results(launcher, curl, title,
                                           lambda: scope.cancelled or not enabled(), deadline)
            except (LinkError, OSError):
                continue
            if scope.cancelled or not enabled():
                return
            verified = [row for row in rows if row.get("id") == digest]
            if verified and not magnet_catalogue.commit_observations("webtorrent", verified):
                return

    try:
        runtime = task_runtime.shared()
        future = runtime.submit("network_probe", runtime.scope(deadline=20.0), run)
    except (OSError, RuntimeError):
        _WEBTORRENT_WARM_LOCK.release()
        return False
    if future is None:
        _WEBTORRENT_WARM_LOCK.release()
        return False
    future.add_done_callback(lambda _: _WEBTORRENT_WARM_LOCK.release())
    return True


def _archive_candidate_deadline(deadline: float, remaining: int) -> float:
    """Give up to three remaining candidates a fair share of source time.

    A slow metadata fetch must not spend all the time reserved for later
    candidates. Recalculate after each response; fast candidates leave their
    unused time for the rest. Never extend the original deadline.
    """
    now = time.monotonic()
    return min(deadline, now + max(1.0, (deadline - now) / min(3, remaining)))


def _archive_query_params(text: str, *, texts: bool = False, fuzzy: bool = False,
                          fields: tuple = ("title", "creator", "subject", "description")) -> list[tuple[str, str]]:
    """The reviewed Advanced Search query; empty when there are no search words.

    Words are exact unless ``fuzzy``, the fallback for when exact finds nothing.
    """
    terms = re.findall(r"[^\W_]+", text, re.UNICODE)[:12]
    if not terms:
        return []
    clauses = ["(" + " OR ".join(find_query.archive_clause(field, term) if fuzzy else f'{field}:"{term}"'
                                 for field in fields) + ")"
               for term in terms]
    scope = ('mediatype:texts AND licenseurl:* AND NOT access-restricted-item:true AND NOT collection:loggedin'
             if texts else 'mediatype:(movies OR audio) AND licenseurl:*')
    query = f'format:"Archive BitTorrent" AND {scope} AND ' + " AND ".join(clauses)
    params = [("q", query), ("rows", str(ARCHIVE_PAGE_SIZE)), ("output", "json")]
    return params + [("fl[]", field) for field in ("identifier", "title", "licenseurl", "downloads",
                                                   "mediatype", "creator", "subject", "description")]


def _archive_search_results(launcher: str, curl: str, text: str, cancelled,
                            deadline: float) -> list[dict]:
    if not _archive_query_params(text):
        return []
    # Reads stop starting in the last fifth: a partial answer beats the source limit.
    last_fifth = (deadline - time.monotonic()) / 5
    rows, partial, failure = magnet_harvest.first_listing(
        sys.modules[__name__], launcher, curl, text, cancelled, deadline,
        reserve=ARCHIVE_METADATA_RESERVE, pages=ARCHIVE_MAX_PAGES)
    results = []
    seen = set()
    candidates = _rank_archive_candidates(rows, text)
    for index, candidate in enumerate(candidates):
        if cancelled():
            raise LinkError(403, guest_messages.ACCESS_REMOVED)
        if deadline - time.monotonic() < 1:
            partial = True
            break
        if index and deadline - time.monotonic() <= last_fifth:  # at least one read is tried
            partial = True
            break
        ident = quote(candidate["archive_id"], safe="")
        url = f"https://archive.org/download/{ident}/{ident}_archive.torrent"
        try:
            candidate_deadline = _archive_candidate_deadline(deadline, len(candidates) - index)
            data = _archive_fetch(launcher, curl, url, 2 * 1024**2, cancelled, candidate_deadline)
        except OversizedResponse:
            continue  # this one item is too big to read; the source is healthy
        except LinkError as exc:
            if exc.status not in (502, 503, 504):
                raise
            if exc.status == 504:
                partial = True  # listed but slow to read: not an outage, no cooldown
            else:
                failure = exc
            continue
        try:
            row = archive_torrent_result(candidate, data)
        except LinkError as exc:
            if exc.status not in (413, 422):
                raise
            continue
        if row["id"] not in seen:
            seen.add(row["id"])
            results.append(row)
            if len(results) >= ARCHIVE_RESULT_LIMIT:
                break
    if cancelled():
        raise LinkError(403, guest_messages.ACCESS_REMOVED)
    if not results and failure is not None:
        raise failure
    return MagnetSearchResults(results, partial_sources=("archive",) if partial or failure else ())


def _archive_texts_search_results(launcher: str, curl: str, text: str, cancelled,
                                  deadline: float) -> list[dict]:
    """Books from the reviewed Archive texts catalogue; copy-only discovery rows.

    Lending-restricted items are excluded before any fetch: the torrent file of
    a restricted item is private and cannot be read anonymously. Torrent
    metadata is still authenticated per candidate, and one bounded document is
    selected; anything else is skipped without failing healthy providers.
    """
    if not _archive_query_params(text, texts=True):
        return []
    # Reads stop starting in the last fifth: a partial answer beats the source limit.
    last_fifth = (deadline - time.monotonic()) / 5
    rows, partial, failure = magnet_harvest.first_listing(
        sys.modules[__name__], launcher, curl, text, cancelled, deadline,
        reserve=ARCHIVE_TEXT_METADATA_RESERVE, pages=ARCHIVE_TEXT_MAX_PAGES, texts=True)
    results = []
    seen = set()
    candidates = _rank_archive_candidates(rows, text)[:ARCHIVE_TEXT_CANDIDATE_LIMIT]
    for index, candidate in enumerate(candidates):
        if cancelled():
            raise LinkError(403, guest_messages.ACCESS_REMOVED)
        if deadline - time.monotonic() < 1:
            partial = True
            break
        if index and deadline - time.monotonic() <= last_fifth:  # at least one read is tried
            partial = True
            break
        ident = quote(candidate["archive_id"], safe="")
        url = f"https://archive.org/download/{ident}/{ident}_archive.torrent"
        try:
            candidate_deadline = _archive_candidate_deadline(deadline, len(candidates) - index)
            data = _archive_fetch(launcher, curl, url, 2 * 1024**2, cancelled, candidate_deadline)
        except OversizedResponse:
            continue  # this one item is too big to read; the source is healthy
        except LinkError as exc:
            if exc.status not in (502, 503, 504):
                raise
            if exc.status == 504:
                partial = True  # listed but slow to read: not an outage, no cooldown
            else:
                failure = exc
            continue
        try:
            row = archive_text_result(candidate, data)
        except LinkError as exc:
            if exc.status not in (413, 422):
                raise
            continue
        if row["id"] not in seen:
            seen.add(row["id"])
            results.append(row)
            if len(results) >= ARCHIVE_TEXT_RESULT_LIMIT:
                break
    if cancelled():
        raise LinkError(403, guest_messages.ACCESS_REMOVED)
    if not results and failure is not None:
        raise failure
    return MagnetSearchResults(results, partial_sources=("archive_texts",) if partial or failure else ())


def _archive_search_command(launcher: str, curl: str, text: str, cancelled,
                            registry: magnet_sources.Registry | None = None,
                            policy: dict | None = None, *, observe=None, cached=None,
                            on_source=None, adapters=None, result_cap=None,
                            indexer_registry=None, continuation=False) -> list[dict]:
    """Search concurrently, optionally reporting bounded rows on the request thread."""
    _take_search_slot(continuation, cancelled)
    scope = None
    futures = {}
    try:
        deadline = time.monotonic() + SEARCH_SECONDS
        policy = magnet_sources.validate_policy(policy) if policy is not None else magnet_sources.DEFAULT_POLICY
        adapters = {"webtorrent": _webtorrent_results, "archive": _archive_search_results,
                    "archive_texts": _archive_texts_search_results, **(adapters or {})}
        cap = result_cap or policy["result_limit"]
        runtime = task_runtime.shared()
        scope = runtime.scope(deadline=SEARCH_SECONDS)
        failures = {}
        results = {}
        plan = magnet_provider_defs.search_plan(policy, SEARCH_SECONDS)
        for provider, budget in plan:
            search = adapters[provider]
            if provider == "webtorrent" and not any(
                    _publisher_title_matches(text, title) for title, _, _ in _WEBTORRENT_FILMS):
                continue
            if registry is not None and not registry.ready(provider):
                failures[provider] = LinkError(503, "A magnet source is temporarily cooling down. Try again shortly.")
                continue
            if cancelled():
                raise LinkError(403, guest_messages.ACCESS_REMOVED)
            # A worker must finish before the coordinator stops waiting, or the
            # rows it verified are thrown away as a timeout.
            limit = min(deadline - SEARCH_SETTLE_SECONDS, time.monotonic() + budget)

            def work(worker_scope, search=search, limit=limit):
                # Runtime returns results, not exceptions; preserve typed provider
                # failures for the coordinator without sharing mutable result lists.
                def stopped():
                    return worker_scope.revoked or cancelled()

                try:
                    if stopped():
                        raise LinkError(403, guest_messages.ACCESS_REMOVED)
                    if limit - time.monotonic() < 1:
                        raise LinkError(504, "Magnet search timed out.")
                    return search(launcher, curl, text, stopped, limit), None
                except Exception as exc:  # noqa: BLE001 - re-raised or classified by coordinator
                    return [], exc

            future = runtime.submit("catalogue", scope, work)
            if future is None:
                failures[provider] = LinkError(503, "Magnet search worker unavailable.")
            else:
                futures[provider] = future

        indexer_snapshot = ()
        indexer_coverage = None
        indexer_rows = ()
        if indexer_registry is not None:
            try:
                indexer_snapshot = indexer_registry.active()
            except (OSError, ValueError):
                indexer_coverage = "unavailable"

        def indexers_current():
            try:
                return (indexer_registry.active() == indexer_snapshot
                        and magnet_sources.Policy().read() == policy)
            except (OSError, ValueError):
                return False

        if indexer_snapshot:
            indexer_coverage = "unavailable"

            def indexer_work(worker_scope):
                def stopped():
                    return worker_scope.cancelled or cancelled() or not indexers_current()

                if stopped():
                    return torznab_search.ReviewedResult((), False, False)
                catalogue = magnet_catalogue.Catalogue(
                    paths.state_dir() / "magnet-catalogue" / "catalogue.sqlite", timeout=0.15)
                return torznab_search.search_enrolled_catalogues(
                    text, indexer_registry, indexer_snapshot, catalogue,
                    magnet_sources.Policy().read, stopped, deadline)

            future = runtime.submit("catalogue", scope, indexer_work)
            if future is not None:
                futures["torznab"] = future

        retained_rows = cached(text, policy) if cached is not None else []
        if cancelled() or scope.revoked:
            raise LinkError(403, guest_messages.ACCESS_REMOVED)
        if on_source is not None and retained_rows:
            on_source("retained", [row.copy() for row in retained_rows[:cap]])

        pending = set(futures.values())
        while pending and not cancelled() and not scope.revoked:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            done, pending = wait(pending, timeout=min(0.1, remaining), return_when=FIRST_COMPLETED)
            for provider, future in futures.items():
                if future not in done:
                    continue
                if cancelled() or scope.revoked:
                    raise LinkError(403, guest_messages.ACCESS_REMOVED)
                if provider == "torznab":
                    try:
                        outcome = None if future.cancelled() else future.result()
                    except (OSError, ValueError):
                        outcome = None
                    if isinstance(outcome, torznab_search.ReviewedResult) and indexers_current():
                        indexer_rows = outcome.rows
                        indexer_coverage = ("complete" if outcome.complete else
                                            "incomplete" if outcome.attempted else "not_checked")
                        if on_source is not None and indexer_rows:
                            on_source("torznab", [row.copy() for row in indexer_rows[:cap]])
                    continue
                outcome = None if future.cancelled() else future.result()
                if outcome is None:  # runtime declined expired work before entry
                    failures[provider] = LinkError(504, "Magnet search timed out.")
                    continue
                rows, error = outcome
                if error is None:
                    results[provider] = rows
                    if on_source is not None and rows:
                        on_source(provider, [row.copy() for row in rows[:cap]])
                elif isinstance(error, LinkError):
                    if error.status not in (413, 422, 502, 503, 504):
                        raise error
                    failures[provider] = error
                elif isinstance(error, (OSError, subprocess.TimeoutExpired)):
                    failures[provider] = LinkError(503, "Magnet source unavailable.")
                else:
                    raise error

        if cancelled() or scope.revoked:
            raise LinkError(403, guest_messages.ACCESS_REMOVED)
        for provider, future in futures.items():
            if future in pending and provider != "torznab":
                failures[provider] = LinkError(504, "Magnet search timed out.")
        unique = {}
        partial_sources = set()
        failure = None
        # Stable provider priority, regardless of completion order.
        for provider, _ in plan:
            if provider in results:
                partial_sources.update(getattr(results[provider], "partial_sources", ()))
                if registry is not None:
                    registry.record(provider, success=not getattr(results[provider], "refused", False))
                if observe is not None:
                    observe(provider, results[provider])
                for row in results[provider]:
                    unique.setdefault(row["id"], row)
            elif provider in failures:
                failure = failures[provider]
                if (registry is not None and provider in futures
                        and failure.status in (502, 503, 504)):
                    registry.record(provider, success=False)
        if cancelled() or scope.revoked:
            raise LinkError(403, guest_messages.ACCESS_REMOVED)
        if indexer_snapshot and not indexers_current():
            indexer_rows, indexer_coverage = (), "not_checked"
        for row in indexer_rows:
            unique.setdefault(row["id"], row)
        for row in retained_rows:
            unique.setdefault(row["id"], row)
        if cancelled() or scope.revoked:
            raise LinkError(403, guest_messages.ACCESS_REMOVED)
        if not unique and failure is not None:
            raise failure
        answer = MagnetSearchResults(
            sorted(unique.values(), key=lambda row: find_query.title_order(text, row.get("title")))[:cap],
            unavailable_sources=failures, partial_sources=partial_sources,
        )
        answer.indexer_coverage = indexer_coverage
        return answer
    finally:
        if scope is not None:
            scope.cancel()
        # A timed-out query must not admit a replacement until every old
        # worker has actually stopped. Callbacks also cover queued cancellation.
        outstanding = list(futures.values())
        if not outstanding:
            _release_search_slot()
        else:
            release_lock = threading.Lock()
            remaining_workers = len(outstanding)

            def settled(_future):
                nonlocal remaining_workers
                with release_lock:
                    remaining_workers -= 1
                    if remaining_workers == 0:
                        _release_search_slot()

            for future in outstanding:
                future.cancel()
                future.add_done_callback(settled)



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
    return bool(callable(verify) and verify("curl", getattr(provider, "archive_curl", None)))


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
            raw = _archive_fetch(provider.launcher, provider.archive_curl, url,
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
            raw = _archive_fetch(provider.launcher, provider.archive_curl, url,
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
        youtube = None
        if (sys.platform.startswith("linux") and sys.prefix != sys.base_prefix
                and not os.environ.get("SMOOTHCAST_LINK_SANDBOX")):
            youtube = shutil.which(str(Path(sys.executable).parent / "yt-dlp"))
        self.tools = {"youtube": youtube or shutil.which("yt-dlp"),
                      "magnet": shutil.which("aria2c")}
        self.probe = media_tools.find_media_tool("ffprobe")
        self.archive_curl = shutil.which("curl")
        self.kinds = frozenset(kinds)
        self._walks: dict[str, SearchWalk] = {}
        self._walk_lock = threading.Lock()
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
                required["curl"] = self.archive_curl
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
                ("curl", self.archive_curl if kind == "magnet" else True),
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
        if cancelled() or not self._read_only_verified("curl", self.archive_curl):
            return None
        try:
            url = ("https://www.youtube.com/oembed?format=json&url="
                   "https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3D" + video_id)
            raw = _archive_fetch(self.launcher, str(self.archive_curl), url, 64 * 1024,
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
        return self._search_verified("magnet", "curl", self.archive_curl)

    def search_magnets(self, value: object, cancelled, on_source=None, more=False) -> list[dict]:
        if not isinstance(value, str) or not 3 <= len(value.strip()) <= 200:
            raise LinkError(400, "Enter a search of 3 to 200 characters.")
        text = _search_text(value)
        if not self.magnet_search_available():
            raise LinkError(503, "Magnet discovery is unavailable in this room. Try again later.")
        policy = magnet_sources.Policy().read()
        addons = stremio_addons.Registry().active()
        streams = any(addon["manifest"]["stream"] for addon in addons)
        if not any(policy.get(key) for key in magnet_sources.ORIGINS):
            if not streams:
                raise LinkError(503, "Magnet catalogues are disabled in host Settings.")
            return self._addon_only(text, addons, policy, cancelled, on_source)
        self._refresh_trackers()
        if more:  # #9183: resume every source past the first answer, uncached
            return magnet_harvest.run(sys.modules[__name__], self.launcher, str(self.archive_curl), text, cancelled, policy,
                                      registry=magnet_sources.Registry(), on_source=on_source,
                                      measure=self._measure_seeds)
        key = (" ".join(re.findall(r"[^\W_]+", text.casefold())), json.dumps(policy, sort_keys=True),
               *([stremio_addons.signature(addons)] if streams else []))
        cached = _MAGNET_CACHE.get(key)
        if cancelled():
            raise LinkError(403, guest_messages.ACCESS_REMOVED)
        if cached is not None:
            if on_source is None:
                self._warm_public_catalogue(policy)
                return MagnetSearchResults(cached)
            # An explicit streamed Find is a refresh, not a ten-minute
            # suppression of live discovery. The cache remains advisory:
            # the final response is built from the canonical live/retained lane.
            on_source("retained", cached[:policy["result_limit"]])
            if cancelled():
                raise LinkError(403, guest_messages.ACCESS_REMOVED)
        addon_rows = self._addon_lane(text, addons, cancelled, on_source, policy["result_limit"])
        try:
            found = _archive_search_command(self.launcher, str(self.archive_curl), text, cancelled,
                                            registry=magnet_sources.Registry(), policy=policy,
                                            observe=magnet_catalogue.commit_observations,
                                            cached=magnet_catalogue.cached_results, on_source=on_source,
                                            indexer_registry=torznab_enrollment.Registry())
        except LinkError as exc:
            if cancelled():
                raise LinkError(403, guest_messages.ACCESS_REMOVED) from exc
            if exc.status in (429, 502, 503, 504) and addon_rows()[0]:
                # The catalogues failed but the host's addons answered: their rows stand alone.
                return self._addon_answer(MagnetSearchResults(()), addon_rows(), text, policy, None, cancelled)
            if (on_source is None or not cached or exc.status not in (429, 502, 503, 504)
                    or magnet_sources.Policy().read() != policy):
                raise
            # The streamed retained event was advisory. If the refresh could
            # not complete, keep that same policy's still-valid observations
            # even when the durable catalogue has not caught up. Do not renew
            # the cache TTL or claim a fresh swarm observation.
            retained = _MAGNET_CACHE.get(key)
            if cancelled():
                raise LinkError(403, guest_messages.ACCESS_REMOVED) from exc
            if not retained:
                raise
            return MagnetSearchResults(retained[:policy["result_limit"]],
                                       unavailable_sources=tuple(name for name in magnet_sources.ORIGINS
                                                                 if policy.get(name) is True))
        self._measure_seeds(found, policy, cancelled)
        if cancelled():
            raise LinkError(403, guest_messages.ACCESS_REMOVED)
        found = self._addon_answer(found, addon_rows(), text, policy, key, cancelled)
        self._warm_public_catalogue(policy)
        return found

    def _addon_lane(self, text: str, addons: list[dict], cancelled, on_source, cap: int):
        """Ask the host's Stremio addons beside the catalogues (#9462).

        Returns a call that waits for ``(rows, complete)``; it never raises for an
        addon that failed, and it reports its rows to ``on_source`` once.
        """
        if not any(addon["manifest"]["stream"] for addon in addons):
            return lambda: ([], True)
        launcher, curl = self.launcher, str(self.archive_curl)
        deadline = time.monotonic() + SEARCH_SECONDS - SEARCH_SETTLE_SECONDS
        runtime = task_runtime.shared()
        scope = runtime.scope(deadline=SEARCH_SECONDS)

        def stopped():
            return cancelled() or scope.revoked or time.monotonic() >= deadline

        def fetch(url: str, limit: int) -> bytes:
            return _archive_fetch(launcher, curl, url, limit, stopped, deadline, max_seconds=10)

        def at_once(jobs):
            futures = [runtime.submit("addons", scope, lambda _scope, job=job: job()) for job in jobs]
            wait([future for future in futures if future is not None],
                 timeout=max(0.0, deadline - time.monotonic()) + 1)
            return [future.result() if future is not None and future.done() and not future.cancelled()
                    else None for future in futures]

        future = runtime.submit("catalogue", scope, lambda _scope: stremio_addons.search(
            text, addons, fetch, stopped, at_once=at_once))
        answer: list = []

        def join():
            if not answer:
                rows, complete = [], False
                if future is not None:
                    wait([future], timeout=max(0.0, deadline - time.monotonic()) + 1)
                    if future.done() and not future.cancelled():
                        rows, complete = future.result()
                scope.cancel()
                answer.append((rows, complete))
                if on_source is not None and rows and not cancelled():
                    on_source("addons", [row.copy() for row in rows[:cap]])
            return answer[0]

        return join

    def _addon_answer(self, found, addon, text: str, policy: dict, key, cancelled):
        """Join addon rows to the catalogue answer, title matches first, and remember them."""
        rows, complete = addon
        if cancelled():
            raise LinkError(403, guest_messages.ACCESS_REMOVED)
        listed = {row["id"] for row in found}
        found.extend(row for row in rows if row["id"] not in listed)
        found.sort(key=lambda row: find_query.title_order(text, row.get("title")))
        del found[policy["result_limit"]:]
        if (key is not None and complete and not found.unavailable_sources and not found.partial_sources
                and found.indexer_coverage in (None, "complete")):
            _MAGNET_CACHE.put(key, found)
        elif key is not None:  # never replayed for a query; submit still needs the listed title and size
            _MAGNET_CACHE.put(("rows", *key), found)
        else:
            _MAGNET_CACHE.put(("rows", "addons", text), found)
        return found

    def _addon_only(self, text: str, addons: list[dict], policy: dict, cancelled, on_source):
        """Every catalogue is off: the host's addons are the whole magnet search."""
        _take_search_slot(False, cancelled)
        try:
            rows, complete = self._addon_lane(text, addons, cancelled, on_source, policy["result_limit"])()
        finally:
            _release_search_slot()
        if cancelled():
            raise LinkError(403, guest_messages.ACCESS_REMOVED)
        if not rows and not complete:
            raise LinkError(502, "Your addons did not answer. Try again shortly.")
        return self._addon_answer(MagnetSearchResults(()), (rows, complete), text, policy, None, cancelled)

    def addon_manifest(self, url: str) -> bytes:
        """Fetch one addon manifest the host is installing, through the qualified curl."""
        if not self._read_only_verified("curl", self.archive_curl):
            raise OSError("Addons need the qualified search worker and curl on this computer.")
        try:
            return _archive_fetch(self.launcher, str(self.archive_curl), url, stremio_addons.MAX_MANIFEST_BYTES,
                                  lambda: False, time.monotonic() + 8)
        except LinkError as exc:
            raise LinkError(502, "That addon address did not answer. Check the link and try again.") from exc

    def maintain_public_catalogue(self, active):
        """Room maintenance may refresh reviewed identities without a user query."""
        if active() and self.magnet_search_available():
            self._warm_public_catalogue(magnet_sources.Policy().read(), active=active)
            self._refresh_trackers(active=active)

    def _warm_public_catalogue(self, policy, *, active=lambda: True):
        if not policy.get("webtorrent") or "magnet" not in getattr(self, "kinds", ()):
            return
        launcher, curl = self.launcher, str(self.archive_curl)

        def enabled():
            return (active() and self.launcher == launcher and str(self.archive_curl) == curl
                    and self.magnet_search_available()
                    and magnet_sources.Policy().read().get("webtorrent") is True)

        _warm_reviewed_catalogue(launcher, curl, enabled)

    def _measure_seeds(self, rows: list[dict], policy: dict, cancelled) -> None:
        """Scrape each result on the best proven trackers, then sort by measured seeders (stable)."""
        book = tracker_book.Book()
        ranked = book.ordered(policy["trackers"], limit=6, schemes=("https",)) if book.enabled() \
            else [u for u in policy["trackers"] if u.startswith("https://")][:6]
        if not ranked or not rows:
            return
        launcher, curl = self.launcher, str(self.archive_curl)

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
                    return _archive_fetch(launcher, curl, url, limit, stopped,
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
            for start in range(0, len(rows), tracker_probe.SCRAPE_BATCH):
                if scope.cancelled or cancelled():
                    break
                batch = rows[start:start + tracker_probe.SCRAPE_BATCH]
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
        """Re-harvest reviewed feeds without delaying search or room maintenance."""
        self.refresh_daily(active=active)
        book = tracker_book.Book()
        if not active():
            return
        owner = magnet_sources.Policy().read()["trackers"]
        if book.owner_due_for_probe(owner, 1):   # re-measured every few hours, managed list on or off
            self.test_trackers(owner, force=False, active=active)
        if not book.enabled():
            return
        launcher, curl = self.launcher, str(self.archive_curl)

        def enabled():
            return (active() and self.launcher == launcher and str(self.archive_curl) == curl
                    and book.enabled())

        def fetch(url: str, limit: int, etag: str | None = None) -> bytes:
            if not enabled():
                raise LinkError(403, guest_messages.ACCESS_REMOVED)
            return _archive_fetch(launcher, curl, url, limit, lambda: not enabled(),
                                  time.monotonic() + 8, etag=etag)

        tracker_book.refresh_in_background(fetch, book, conditional=fetch, active=enabled)

    def test_trackers(self, owner, *, force: bool = True, active=lambda: True) -> bool:
        """Measure the owner's own announce trackers in the background (#9559); True when started.

        Uses the same qualified curl and the same harmless scrape as the managed check.
        Nothing is measured when the egress tool is not verified.
        """
        if not active() or not self._read_only_verified("curl", self.archive_curl):
            return False
        launcher, curl = self.launcher, str(self.archive_curl)

        def enabled():
            return active() and self.launcher == launcher and str(self.archive_curl) == curl

        def fetch(url: str, limit: int) -> bytes:
            if not enabled():
                raise LinkError(403, guest_messages.ACCESS_REMOVED)
            return _archive_fetch(launcher, curl, url, limit, lambda: not enabled(), time.monotonic() + 6)

        return owner_trackers.test_in_background(fetch, owner, force=force, active=enabled)

    def refresh_daily(self, *, active=lambda: True) -> None:
        """Start the day's source check through the qualified curl, or not at all."""
        if not active() or not self._read_only_verified("curl", self.archive_curl):
            return
        launcher, curl = self.launcher, str(self.archive_curl)

        def fetch(url: str, limit: int) -> bytes:
            # GitHub and Wikimedia ask for a named agent; the SPARQL query takes about 8 s.
            if not active():
                raise LinkError(403, guest_messages.ACCESS_REMOVED)
            return _archive_fetch(launcher, curl, url, limit, lambda: not active(), time.monotonic() + 25,
                                  user_agent="SmoothCast/2 (https://github.com/gmanldn/smoothcast)", max_seconds=20)

        find_extras.refresh_in_background(fetch)

    def readiness_text(self, kind: str) -> str:
        row = self.readiness()[kind]
        if row["missing"]:
            return "Missing: " + ", ".join(row["missing"]) + "."
        return ("Worker configured; OS isolation is not verified. "
                + ("Enabled on next room restart." if row["enabled_by_owner"] else "Owner permission is off."))

    def _run(self, executable, args, directory, cancelled, progress, deadline, watch=None):
        if cancelled():
            raise LinkError(409, guest_messages.DOWNLOAD_CANCELLED)
        if shutil.disk_usage(directory).free < FREE_RESERVE + MAX_BYTES:
            raise LinkError(507, "There is not enough space on the SmoothCast computer for that download.")
        command = [self.launcher, str(executable), *args]
        kwargs = {"start_new_session": True} if os.name == "posix" else {}
        try:
            process = subprocess.Popen(command, cwd=directory, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kwargs)
        except OSError:
            raise LinkError(503, guest_messages.LINK_DOWNLOADS_UNAVAILABLE) from None

        def read_progress():
            assert process.stdout is not None
            try:
                while line := process.stdout.readline(4096):
                    yt = re.search(rb"SC_PROGRESS ([0-9]+) ([0-9]+|NA)", line)
                    bt = re.search(rb"\[#\w+ ([0-9]+)B/([0-9]+)B", line)
                    match = yt or bt
                    if match:
                        try:
                            done = int(match[1])
                            total = int(match[2]) if match[2].isdigit() else None
                            progress(done, total)
                        except Exception:  # noqa: BLE001 - keep draining or the worker blocks on a full pipe
                            continue
            except (OSError, ValueError):
                return

        runtime = task_runtime.shared()
        reader_scope = runtime.scope(deadline=max(0.0, deadline - time.monotonic()))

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
                if time.monotonic() >= deadline:
                    raise LinkError(504, "The download took too long and was stopped.")
                if _tree_bytes(directory) > MAX_BYTES or shutil.disk_usage(directory).free < FREE_RESERVE:
                    raise LinkError(507, "The SmoothCast computer has reached its download storage limit.")
                if watch is not None and time.monotonic() >= next_watch:
                    next_watch = time.monotonic() + 1.0
                    try:
                        watch()
                    except Exception:  # noqa: BLE001 - a status probe must never fail the download
                        pass
                time.sleep(0.25)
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
        if source.kind == "youtube":
            stage("downloading")
            self._run(tool, [
                "--ignore-config", "--no-cache-dir", "--no-playlist", "--no-cookies",
                "--no-cookies-from-browser", "--match-filter", "!is_live",
                "--max-filesize", str(limit), "--socket-timeout", "20",
                "--retries", "2", "--format", "best[ext=mp4]/best",
                "--restrict-filenames", "--output", "%(title).100B.%(ext)s",
                "--newline", "--progress", "--progress-template",
                "download:SC_PROGRESS %(progress.downloaded_bytes)s %(progress.total_bytes)s",
                "--", source.url,
            ], directory, cancelled, progress, deadline)
            candidates = [p for p in directory.iterdir() if p.suffix.lower() in MEDIA_SUFFIXES]
            if len(candidates) != 1:
                raise LinkError(422, "The source did not produce exactly one media file.")
            path = _safe_media(directory, candidates[0])
        else:
            # Do not pass guest-supplied trackers/webseeds to the worker.
            # First download only metadata, authenticate and inspect it.
            policy = magnet_sources.Policy().read()
            book = tracker_book.Book()
            # A direct magnet may be the first request on a fresh installation.
            # Use bundled endpoints immediately and refresh only via qualified curl.
            if book.enabled() and self._read_only_verified("curl", self.archive_curl):
                self._refresh_trackers()
            ranked = book.ordered(policy["trackers"]) if book.enabled() else book.owner_ranked(policy["trackers"])
            book.record_use([u for u in ranked if u not in policy["trackers"]])
            # Trackers the addon listed for this torrent follow the owner's own (#9462).
            hints = stremio_addons.hints_for(source.identity)
            ranked = [*ranked, *(u for u in hints["trackers"] if u not in ranked)]
            common = [
                "--no-conf=true", "--enable-rpc=false", "--seed-time=0",
                *magnet_sources.tracker_options(policy, ranked),
                "--enable-dht6=false", "--bt-enable-lpd=false",
                "--enable-peer-exchange=false", "--file-allocation=none",
                "--bt-max-peers=32",
                "--max-overall-download-limit=" + torrent_bandwidth.download_limit_arg(
                    self.playback_state() if self.playback_state else None),
                "--max-overall-upload-limit=128K", "--summary-interval=1",
                "--human-readable=false", "--bt-stop-timeout=120",
                "--dht-file-path=" + str(directory / "dht.dat"),
                "--dir=" + str(directory), "--allow-overwrite=false",
                "--auto-file-renaming=false",
            ]
            stage("resolving")
            self._run(tool, [*common, "--bt-metadata-only=true", "--bt-save-metadata=true",
                             "--", source.url], directory, cancelled, progress, deadline)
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
            self._run(tool, bt_download_args(common, payload, selected.index, str(clean)),
                      directory, cancelled, progress, deadline, **({"watch": watch} if watch else {}))
            path = _safe_media(payload, payload / selected.relative)
            book.record_use([u for u in ranked if u not in policy["trackers"]], success=True)
            if path.stat().st_size != selected.size:
                raise LinkError(422, "Torrent media size does not match verified metadata.")
        stage("verifying")
        if cancelled():
            raise LinkError(409, guest_messages.DOWNLOAD_CANCELLED)
        # ffprobe receives a local file, with network protocols disabled.
        try:
            result = subprocess.run(
                [self.launcher, str(self.probe), "-v", "error", "-protocol_whitelist", "file,pipe",
                 "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
                cwd=directory, capture_output=True, timeout=30, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise LinkError(422, "The acquired media could not be verified.") from None
        if result.returncode or not {b"audio", b"video"} & set(result.stdout.splitlines()):
            raise LinkError(422, "The acquired file has no readable audio or video stream.")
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
                      "stage": job.stage,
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
                    and (self._worker is not None
                         or any(job.stage not in TERMINAL for job in self._jobs.values())))

    def rebind_idle_provider(self, provider) -> bool:
        """Publish a qualified capability gain without replacing the journal.

        Admission and the worker lifecycle share this lock. A pending or
        delivering job must finish on its original provider; never cancel it.
        """
        with self._lock:
            if (self._closed or self._journal_error or self._worker is not None
                    or any(job.stage not in TERMINAL for job in self._jobs.values())):
                return False
            if provider.kinds != self.provider.kinds:
                return False
            current = self.provider.capabilities()
            fresh = provider.capabilities()
            if any(ok and not fresh.get(kind) for kind, ok in current.items()):
                return False
            if not any(ok and not current.get(kind) for kind, ok in fresh.items()):
                return False
            self.provider = provider
            self._revision += 1
            return True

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

    def search_magnets(self, owner: str, value: object, on_source=None, more=False) -> list[dict]:
        search = getattr(self.provider, "search_magnets", None)
        if not self.magnet_search_available() or not callable(search):
            raise LinkError(503, "Archive search is unavailable in this room.")
        def cancelled():
            return self._closed or not self.owner_active(owner)
        if cancelled():
            raise LinkError(403, guest_messages.ACCESS_REMOVED)
        def report(source, rows):
            if on_source is not None and not cancelled():
                on_source(source, rows)

        options = {"more": True} if more else {}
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
            if not self.capabilities().get(source.kind):
                raise LinkError(503, guest_messages.LINK_DOWNLOADS_UNAVAILABLE)
            return self._enqueue(owner, source, request, cast=intent)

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
                               and not self._shared_failed(job)):
                raise LinkError(404, "That download is not available to retry.")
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
                               and not self._shared_failed(job)):
                raise LinkError(404, "That download is not available.")
            if job.stage != "failed":
                raise LinkError(409, "Only a failed download can be removed here.")
            previous_jobs = self._jobs.copy()
            previous_requests = self._requests.copy()
            # Receipts are insertion-ordered; dismiss this failed attempt and
            # its older failed predecessors, but never a newer attempt or
            # a receipt recording successful/uncertain delivery.
            dismissed = set()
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
            if any(j.stage not in TERMINAL for j in self._jobs.values()):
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
                 cast: dict | None = None) -> str:
        """Caller holds _lock: create or join the one attempt for *source*."""
        same = [j for j in self._jobs.values() if j.source == source]
        for job in same:
            if job.stage not in {"failed", "cancelled", "ready", "delivery_uncertain"}:
                if job.speculative and not speculative:
                    job.speculative = False  # a user wants it: promote, keep the transfer
                    self._revision += 1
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
        if sum(j.stage not in TERMINAL and not j.speculative for j in self._jobs.values()) >= MAX_PENDING:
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
        if self._worker is None:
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
                    shutil.rmtree(directory, ignore_errors=True)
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
            latest_by_source = {j.source: j.id for j in self._jobs.values()}
            return [{"id": j.id, "kind": j.source.kind, "title": j.title, "stage": j.stage,
                     "superseded": j.stage == "failed" and latest_by_source[j.source] != j.id,
                     "received": j.received, "total": j.total, "rate": j.rate, "error": j.error,
                     "elapsed": (None if j.stage in TERMINAL and not j.ended_at
                                 else round((j.ended_at or time.monotonic()) - j.started_at, 1)),
                     "playable": j.playable, "tail_ready": j.tail_ready,
                     "container_duration": j.container_duration,
                     "catalogue_size": j.catalogue_size, "search_seeds": j.search_seeds,
                     "search_seeds_at": j.search_seeds_at,
                     "speculative": j.speculative, "executor": "room host", "interrupted": j.interrupted and j.stage == "cancelled",
                     "cancelling": j.cancel.is_set() and j.stage not in TERMINAL,
                     "can_cancel": adopter and bool(j.owner) and j.owner == owner and j.stage not in TERMINAL | {"queueing"},
                     "can_retry": adopter and ((j.owner == owner and j.stage in {"failed", "cancelled"})
                                               or _adoptable(j) or self._shared_failed(j)),
                     "can_remove": adopter and self._shared_failed(j),
                     "can_watch": adopter and not self._closed and j.stage == "failed"
                     and j.source.kind == "youtube" and latest_by_source[j.source] == j.id}
                    for j in self._jobs.values()]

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
            if job.stage == "pending":
                self._change(job, stage="cancelled", error=guest_messages.DOWNLOAD_CANCELLED)
                self._save()

    def revoke(self, owners):
        with self._lock:
            for job in self._jobs.values():
                if job.owner in owners and job.stage not in TERMINAL and job.stage != "queueing":
                    job.cancel.set()
                    if job.stage == "pending":
                        self._change(job, stage="cancelled", error=guest_messages.ACCESS_REMOVED)
            self._save()

    def close(self):
        with self._lock:
            self._closed = True
            if self._worker_scope is not None:
                self._worker_scope.cancel()
            for job in self._jobs.values():
                if job.stage not in TERMINAL and job.stage != "queueing":
                    # A user's Cancel or a revoke already set the event: those stay plain cancels.
                    job.interrupted = not job.cancel.is_set()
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


def peer_engine_preflight(provider) -> str:
    """Missing native engines must not replace a working HTTP-only launcher."""
    required = {"aria2c": provider.tools.get("magnet"),
                "curl": provider.archive_curl, "ffprobe": provider.probe}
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
        if (args.setup_peer or args.setup_http) and os.environ.get("SMOOTHCAST_LINK_SANDBOX"):
            print(json.dumps({"setup": "custom_launcher_configured",
                              "repair": "Remove the explicit launcher override before selecting a bundled launcher."}))
            return 1
        if args.setup_peer:
            missing = peer_engine_preflight(CommandProvider())
            if missing:
                print(json.dumps({"setup": "missing_peer_engines", "repair": missing}, indent=2))
                return 1
        if args.setup_peer or args.setup_http:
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
            ("curl", provider.archive_curl, "--version")):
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
                    ("curl", provider.archive_curl, "--version")):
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
                             ("curl", provider.archive_curl))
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
