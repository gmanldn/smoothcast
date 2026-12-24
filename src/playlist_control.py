"""Portable playlist I/O for local SmoothCast media files (M3U, PLS, XSPF in; M3U out).

Never alter playback preferences when importing a playlist. Parsing is pure
relative to the playlist location and does not probe media or invoke GTK.
"""
from __future__ import annotations

import html
import os
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

import store


class PlaylistError(ValueError):
    """Unable to read or save a local playlist."""


MAX_ENTRIES = 10_000  # lines examined: each costs a resolve() and stat on the owner thread


def _read_text(path: Path) -> str:
    """Playlist text in whatever encoding it was saved; never replaces characters.

    ``.m3u8`` is UTF-8 by definition, but ``.m3u``/``.pls`` from Windows players
    are usually in the machine's legacy code page.
    """
    if path.stat().st_size > 4 * 1024 * 1024:
        raise PlaylistError("Playlist is too large (maximum 4 MiB)")
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        import subtitle_charset  # generic legacy code-page detection
        try:
            return data.decode(subtitle_charset.detect(data))
        except UnicodeDecodeError:
            return data.decode("cp1252")


def _entries(text: str, suffix: str) -> list[tuple[str, bool]]:
    """Raw ``(entry, is_uri)`` pairs in order for M3U, PLS or XSPF text."""
    if suffix == ".xspf" or re.match(r"(?i)\s*<(?:\?xml|playlist)\b", text):
        # No XML parser: nothing here can expand entities or fetch a DTD.
        return [(html.unescape(found).strip(), True)
                for found in re.findall(r"(?is)<location\s*>(.*?)</location\s*>", text)]
    # Only CR/LF end an entry; str.splitlines()/strip() would also cut a file
    # name at U+2028, U+0085, VT, FF or 0x1c-0x1e, which save_playlist writes verbatim.
    lines = [raw.strip(" \t") for raw in re.split(r"\r\n|\r|\n", text)]
    if suffix == ".pls" or next((line for line in lines if line), "").casefold() == "[playlist]":
        return [(found[1].strip(" \t"), False) for line in lines
                if (found := re.match(r"(?i)file\d+\s*=(.*)", line))]
    return [(line, False) for line in lines if line and not line.startswith("#")]


def _local(entry: str, is_uri: bool) -> str | None:
    """The local path an entry names, or None for a stream or remote address."""
    if entry[:5].casefold() == "file:":
        parts = urlsplit(entry)
        if parts.netloc.casefold() not in ("", "localhost"):
            return None
        from urllib.request import url2pathname  # heavy import: only for file:// entries
        return url2pathname(parts.path)
    if "://" in entry:
        return None
    return unquote(entry) if is_uri else entry


def load_playlist(path: Path) -> tuple[list[str], int]:
    """Return (unique existing local paths, skipped entries) from a playlist.

    Reads M3U/M3U8, PLS and XSPF. Resolve relative entries against the
    playlist directory, not the current working directory. Accept ``file://``
    entries (VLC) and, off Windows, relative paths written with backslashes.
    Ignore metadata/comments, non-local URLs and missing entries. Bound
    parsing size to avoid hanging the GTK event loop.
    """
    path = Path(path).expanduser()
    try:
        entries = _entries(_read_text(path), path.suffix.lower())
    except PlaylistError:
        raise
    except (OSError, UnicodeError) as exc:
        raise PlaylistError(f"Cannot read playlist: {exc}") from exc

    result: list[str] = []
    seen: set[str] = set()
    skipped = 0
    examined = 0
    for raw, is_uri in entries:
        if not raw:
            continue
        examined += 1
        if examined > MAX_ENTRIES:
            skipped += 1        # surplus is reported as skipped, never resolved
            continue
        entry = _local(raw, is_uri)
        if entry is None or not entry or "\0" in entry:
            skipped += 1
            continue
        try:
            candidate = _resolve(path.parent, entry)
            if candidate is None and os.sep == "/" and "\\" in entry and ":" not in entry[:3]:
                # A playlist made on Windows: the same relative path, other separator.
                candidate = _resolve(path.parent, entry.replace("\\", "/"))
            if candidate is None:
                skipped += 1
                continue
        except (OSError, ValueError, RuntimeError):
            skipped += 1
            continue
        normalized = str(candidate)
        if normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result, skipped


def _resolve(folder: Path, entry: str) -> Path | None:
    """The existing file an entry names, relative to the playlist's folder."""
    # expanduser raises RuntimeError for an unknown "~user"; Python 3.10
    # also raises it from resolve() on a symlink loop. The caller skips such entries.
    candidate = Path(entry)
    # Test the raw entry: Path drops a leading "./", which anchors a
    # literal "~name" file that must not be expanded as a home directory.
    if entry.startswith("~"):
        candidate = candidate.expanduser()
    if not candidate.is_absolute():
        candidate = folder / candidate
    candidate = candidate.resolve()
    return candidate if candidate.is_file() else None


def save_playlist(path: Path, items: list[str]) -> None:
    """Atomically save a local M3U playlist so interrupted writes cannot lose it."""
    if not items:
        raise PlaylistError("Queue is empty")
    try:
        path = Path(path).expanduser().resolve()
    except UnicodeEncodeError:
        raise PlaylistError("Playlist path cannot be saved as UTF-8 text") from None
    entries: list[str] = []
    for item in items:
        # M3U is line-oriented: a newline in one source path would inject
        # an unrelated queued item into the exported playlist.
        if any(char in str(item) for char in ("\n", "\r", "\0")):
            raise PlaylistError("Media path contains an invalid line or null character")
        try:
            media = Path(item).expanduser().resolve()
        except UnicodeEncodeError:
            raise PlaylistError("Media path cannot be saved as UTF-8 text") from None
        try:
            # Relocating a playlist and its sibling media tree should preserve
            # playback order without hand-editing paths.
            entry = os.path.relpath(media, path.parent)
        except ValueError:
            # On Windows, relpath across different drive letters is invalid.
            # Preserve an absolute path rather than failing to save the queue.
            entry = str(media)
        if entry[:1] in ("#", "~") or entry[:1].isspace():
            # load_playlist reads "#..." as a comment, expands "~..." as a home
            # directory and strips leading whitespace: anchor the entry instead.
            entry = os.path.join(os.curdir, entry)
        entries.append(entry)
    data = "#EXTM3U\n" + "".join(entry + "\n" for entry in entries)
    try:
        # A non-UTF-8 file name reaches here as a lone surrogate; it cannot be written
        # to a UTF-8 playlist, and must fail as a playlist error, not an uncaught crash.
        payload = data.encode("utf-8")
    except UnicodeEncodeError:
        raise PlaylistError("Media path cannot be saved as UTF-8 text") from None
    try:
        store.replace_bytes(path, payload)
    except OSError as exc:
        raise PlaylistError(f"Cannot save playlist: {exc}") from exc


_DIGITS = re.compile(r"(\d+)")
# S01E02 / s1.e2 / S01E02E03 (first episode wins) and the 1x02 style. The
# lookarounds stop "mix02" or "1080x1920" style names matching by accident.
_EPISODE = re.compile(
    r"(?<![a-z0-9])s(\d{1,3})[ ._-]?e(\d{1,4})(?!\d)"
    r"|(?<![a-z0-9])(\d{1,2})x(\d{2,3})(?![a-z0-9])",
    re.IGNORECASE,
)


def natural_key(text: str) -> tuple:
    """Sort key where digit runs compare as numbers: ep2 < ep10, not ep10 < ep2."""
    return tuple(
        (0, int(part), "") if index % 2 else (1, 0, part)
        for index, part in enumerate(_DIGITS.split(str(text).casefold()))
        if part != ""
    )


def episode_of(name: str) -> tuple[int, int] | None:
    """Return (season, episode) from an SxxExx / NxNN file name, else None."""
    found = _EPISODE.search(Path(str(name)).stem)
    if found is None:
        return None
    season, episode = (found.group(1), found.group(2)) if found.group(1) else (
        found.group(3), found.group(4))
    return int(season), int(episode)


def natural_order(paths: list[str]) -> list[str]:
    """Order a batch the way people expect season/episode files to play.

    Within a folder: files with an episode marker by (season, episode), then
    the rest by natural name; folders compare naturally. Never used for M3U
    playlists, whose authored order is preserved. Stable for equal keys.
    """
    def key(path: str):
        item = Path(path)
        episode = episode_of(item.name)
        return (
            natural_key(str(item.parent)),
            (0, *episode) if episode else (1, 0, 0),
            natural_key(item.name),
            str(path),
        )
    return sorted(paths, key=key)


def matches_query(path: str, query: str, *, display_title: str = "") -> bool:
    """Match visible title and legacy source terms, in any order."""
    haystack = f"{path} {display_title}".casefold()
    return all(term in haystack for term in str(query).casefold().split())


def selection_after_move(selected: int | None, source: int, target: int) -> int | None:
    """Track the selected media identity when one entry moves to a new index."""
    if selected == source:
        return target
    if selected is not None:
        if source < selected <= target:
            return selected - 1
        if target <= selected < source:
            return selected + 1
    return selected


def selection_after_remove(
    selected: int | None, removed: int, remaining: int,
) -> int | None:
    """Keep the selected file, or select a neighbour when it is removed."""
    if selected is None or remaining <= 0:
        return None
    if selected == removed:
        return min(removed, remaining - 1)
    return selected - 1 if selected > removed else selected
