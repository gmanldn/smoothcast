"""Names the upload protocol accepts, and its one safe rejection type.

Split from ``portal_uploads`` (#5527). Pure: no I/O.
"""
from __future__ import annotations

from pathlib import Path
import re
import unicodedata

VIDEO_SUFFIXES = frozenset({
    ".mp4", ".m4v", ".mkv", ".mov", ".avi", ".webm", ".ts", ".mpeg", ".mpg", ".wmv",
    ".m2ts", ".mts", ".vob", ".flv", ".ogv", ".3gp", ".3g2",
})
AUDIO_SUFFIXES = frozenset({
    ".mp3", ".aac", ".m4a", ".flac", ".ogg", ".opus", ".wav", ".aiff", ".aif",
    ".wma", ".oga", ".mka",
})


# Bidirectional overrides, isolates and marks: they reorder the displayed name so
# "holiday<RLO>4pm.mp3" reads as "holidaymp3.mp4". Joiners (ZWJ/ZWNJ) stay: real names need them.
_BIDI = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


class UploadError(ValueError):
    """A safe rejection from the authenticated portal upload protocol."""

    def __init__(self, status: int, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


def _safe_name(value: object, *, allow_other: bool = False) -> tuple[str, str, bool]:
    if not isinstance(value, str):
        raise UploadError(400, "Choose an audio or video file to upload")
    name = unicodedata.normalize("NFC", value.strip()).replace("\\", "/").rsplit("/", 1)[-1]
    try:
        too_long = len(name.encode("utf-8")) > 240
    except UnicodeEncodeError:  # lone surrogate (JSON \ud800 escape)
        too_long = True
    if (not name or too_long
            or any(ord(char) < 32 or ord(char) == 127 or char in _BIDI for char in name)):
        raise UploadError(400, "Rename this file and try uploading it again.")
    suffix = Path(name).suffix.lower()
    if suffix not in VIDEO_SUFFIXES | AUDIO_SUFFIXES and not allow_other:
        raise UploadError(422, "Choose a supported audio or video file")
    if allow_other and suffix and not re.fullmatch(r"\.[A-Za-z0-9]{1,16}", suffix):
        raise UploadError(422, "Rename this file and try sharing it again.")
    if allow_other and not suffix:
        suffix = ".bin"
    return name, suffix, suffix in AUDIO_SUFFIXES
