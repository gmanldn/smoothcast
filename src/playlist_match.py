"""Match a playlist file's entries to the shared library (#8199). Pure and bounded.

A room visitor may open an M3U, PLS or XSPF playlist they already have. Its lines are
paths from some other computer, so nothing here opens a path: each entry is matched by
file name, then by as many trailing folder names as agree, against files already in
this computer's shared library folders. Network addresses in a playlist are never
fetched; they are reported back as left out.
"""
from __future__ import annotations

import re
import sqlite3
from urllib.parse import unquote

import input_playlist_descriptor
import search_engine

MAX_ITEMS = 500
MAX_MISSING = 100
NOT_FOUND = "not in a shared library"
NETWORK = "an internet address; paste it as a link instead"
REFUSED = "not a usable entry"
_SPLIT = re.compile(r"[\\/]+")
_URL = re.compile(r"(?i)^\s*(https?|rtsp|rtmp|mms|udp|rtp)://")
_MARKED = re.compile(r"(?is)^\ufeff?\s*(#EXTM3U|\[playlist\]|<\?xml|<playlist)")
EXTENSIONS = ("m3u", "m3u8", "pls", "xspf")


def _parts(target: str) -> list[str]:
    """Folder and file names of a playlist path, compared case-insensitively."""
    return [p.casefold() for p in _SPLIT.split(unquote(target).strip()) if p not in ("", ".")]


def _name(target: str) -> str:
    bits = [p for p in _SPLIT.split(target.strip()) if p]
    return (bits[-1] if bits else target.strip())[:120]


def _suffix(wanted: list[str], have: list[str]) -> int:
    """How many trailing names agree (the file name is the first)."""
    n = 0
    while n < len(wanted) and n < len(have) and wanted[-1 - n] == have[-1 - n]:
        n += 1
    return n


def match(conn: sqlite3.Connection, folder_ids: list[str], text: object, hint: str = "") -> dict:
    """Parse ``text`` and return library items in playlist order plus what was left out."""
    parsed = input_playlist_descriptor.parse_playlist(text, hint=hint)
    if parsed.reason == "ok" and str(hint).lower() not in EXTENSIONS and not _MARKED.match(text):
        # Any text file reads as a bare M3U list; only take one that is named or marked as a playlist.
        parsed = input_playlist_descriptor.PlaylistResult("", (), (), False, "unknown format")
    if parsed.reason != "ok":
        return {"ok": False, "reason": parsed.reason, "format": parsed.format,
                "items": [], "missing": [], "entries": 0, "truncated": False}
    missing = [{"name": _name(str(target)), "reason": NETWORK if _URL.match(str(target)) else REFUSED}
               for target, _why in parsed.rejected]
    wanted, order = {}, []
    for entry in parsed.entries:
        if entry.kind != "local":
            missing.append({"name": _name(entry.target), "reason": NETWORK})
            continue
        parts = _parts(entry.target)
        if not parts:
            missing.append({"name": _name(entry.target), "reason": REFUSED})
            continue
        order.append((entry, parts))
        wanted.setdefault(parts[-1], [])
    best: dict[int, tuple[int, str, str]] = {}          # entry index -> (agreeing names, rel_path, key)
    folders = list(folder_ids)[:64]
    if folders and wanted:
        marks = ",".join("?" * len(folders))
        by_name: dict[str, list[tuple[list[str], str, str]]] = {}
        for key, rel in conn.execute(
                f"SELECT content_key, rel_path FROM entries WHERE folder_id IN ({marks})"
                " AND kind IN ('video','music') ORDER BY rel_path, content_key", folders):
            have = _parts(rel or "")
            if have and have[-1] in wanted:
                by_name.setdefault(have[-1], []).append((have, rel, key))
        for index, (_entry, parts) in enumerate(order):
            for have, rel, key in by_name.get(parts[-1], ()):
                score = _suffix(parts, have)
                if index not in best or score > best[index][0]:      # first in path order wins a tie
                    best[index] = (score, rel, key)
    matched = [i for i in range(len(order)) if i in best]
    kept = matched[:MAX_ITEMS]
    rows = {}
    keys = sorted({best[i][2] for i in kept})
    for start in range(0, len(keys), 200):
        chunk = keys[start:start + 200]
        for values in conn.execute(
                f"SELECT {search_engine.SELECT} FROM entries e WHERE e.content_key IN "
                f"({','.join('?' * len(chunk))})", chunk):
            row = dict(zip(search_engine.COLS, values))
            rows[row["content_key"]] = row
    items = [search_engine._item(rows[best[i][2]]) for i in kept if best[i][2] in rows]
    for index, (entry, _wanted) in enumerate(order):
        if index not in best:
            missing.append({"name": _name(entry.target), "reason": NOT_FOUND})
    return {"ok": True, "reason": "ok", "format": parsed.format, "items": items,
            "entries": len(parsed.entries) + len(parsed.rejected),
            "missing": missing[:MAX_MISSING], "missing_count": len(missing),
            "truncated": bool(parsed.truncated or len(matched) > MAX_ITEMS)}
