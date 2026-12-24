"""Reading playlists other players write: M3U/M3U8, PLS and XSPF text. Pure, no GTK.

Entries come back as written; ``playlist_control`` bounds, resolves and filters them.
"""
from __future__ import annotations

import html
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit


def decode_playlist(path: Path) -> str:
    """Playlist text in whatever encoding it was saved; never replaces characters.

    ``.m3u8`` is UTF-8 by definition, but ``.m3u``/``.pls`` from Windows players
    are usually in the machine's legacy code page.
    """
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


def entries(text: str, suffix: str) -> list[tuple[str, bool]]:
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


def local(entry: str, is_uri: bool) -> str | None:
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
