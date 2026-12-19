"""Untrusted acquisition names made safe to show and to use as a file stem (#589).

Split from ``mesh_acquisition_transfer`` (#5527). Pure: no I/O.
"""
from __future__ import annotations

import re
import unicodedata

MEDIA_EXTENSIONS = frozenset({
    ".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".ts",
    ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wav",
})
MAX_NAME_CHARS = 100
MAX_NAME_BYTES = 200
_NAME_BAD = re.compile(r'[<>:"/\\|?*]+')
_RESERVED = frozenset({"con", "prn", "aux", "nul", *(f"com{n}" for n in range(1, 10)),
                       *(f"lpt{n}" for n in range(1, 10))})


def display_name(value: object) -> str | None:
    """Sanitise an untrusted, optional title for DISPLAY and as a file stem.

    Returns None when nothing usable remains (callers keep the legacy name).
    Control/format/bidi/unassigned characters and path separators are removed,
    the result is bounded, and it is never a dot name or a Windows device name.
    Never use the raw peer value for a filesystem path.
    """
    if not isinstance(value, str):
        return None
    text = unicodedata.normalize("NFC", value[:4 * MAX_NAME_CHARS])
    text = "".join(" " if ch.isspace() else ch for ch in text
                   if ch.isspace() or not unicodedata.category(ch).startswith("C"))
    text = _NAME_BAD.sub("_", text)
    text = re.sub(r" {2,}", " ", text).strip(" .")[:MAX_NAME_CHARS]
    while len(text.encode("utf-8")) > MAX_NAME_BYTES:
        text = text[:-1]
    text = text.strip(" .")
    if not text or text.split(".")[0].strip().lower() in _RESERVED:
        return None
    return text
