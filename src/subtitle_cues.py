"""Timed sidecar/embedded cue indexing for scrub-time previews.

Split from subtitle_encoding (complexity budget); names are re-exported there.
No GTK or third-party modules.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
import html
import math
from pathlib import Path
import re
import stat
import subprocess

import media_tools
from subtitle_encoding import (MAX_SUBTITLE_BYTES, SubtitleEncodingError,
                               _cue_time, _read_regular, decode_srt, decode_text,
                               name_language)


# Scrub-time sidecar previews are parsed once in a worker, never on GTK motion.
# A compact immutable index makes every subsequent cue lookup logarithmic.
_ASS_FORMAT = ("layer", "start", "end", "style", "name",
               "marginl", "marginr", "marginv", "effect", "text")
_PREVIEW_SUFFIXES = frozenset({".srt", ".vtt", ".ass", ".ssa"})


@dataclass(frozen=True)
class TimedCues:
    cues: tuple[tuple[float, float, str], ...] = ()
    starts: tuple[float, ...] = ()
    max_ends: tuple[float, ...] = ()


def _caption_plain_text(value: str) -> str:
    """Strip ASS override tags and simple markup without interpreting HTML."""
    value = re.sub(r"\{[^{}]*\}", "", value)
    value = value.replace(r"\N", " ").replace(r"\n", " ")
    value = re.sub(r"<[^<>]*>", "", value)
    return " ".join(html.unescape(value).split())[:240]


def _parse_timed_cues(text: str, suffix: str) -> TimedCues:
    """Parse bounded UTF-8 subtitle text into a scrub-time cue index."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    items: list[tuple[float, float, str]] = []
    if suffix in {".ass", ".ssa"}:
        columns: tuple[str, ...] = _ASS_FORMAT
        in_events = False
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("["):
                in_events = stripped.casefold() == "[events]"
                continue
            if not in_events:
                continue
            if stripped.casefold().startswith("format:"):
                columns = tuple(key.strip().casefold() for key in stripped[7:].split(","))
                continue
            if not stripped.casefold().startswith("dialogue:"):
                continue
            # In ASS the final Text field may contain commas. Other layouts
            # cannot be parsed safely without a full grammar: skip them.
            if not columns or columns[-1] != "text" or not {"start", "end"} <= set(columns):
                continue
            values = stripped[9:].lstrip().split(",", len(columns) - 1)
            if len(values) != len(columns):
                continue
            start = _cue_time(values[columns.index("start")])
            end = _cue_time(values[columns.index("end")])
            caption = _caption_plain_text(values[-1])
            if start is not None and end is not None and end > start and caption:
                items.append((start, end, caption))
    else:
        for block in re.split(r"\n[ \t]*\n", text):
            lines = block.splitlines()
            marker = next((index for index, line in enumerate(lines[:3])
                           if "-->" in line), None)
            if marker is None:
                continue
            left, right = lines[marker].split("-->", 1)
            start = _cue_time(left)
            end = _cue_time(right.strip().split()[0]) if right.strip() else None
            caption = _caption_plain_text(" ".join(lines[marker + 1:]))
            if start is not None and end is not None and end > start and caption:
                items.append((start, end, caption))
    items.sort(key=lambda cue: (cue[0], cue[1]))
    starts: list[float] = []
    max_ends: list[float] = []
    maximum = 0.0
    for start, end, _text in items:
        starts.append(start)
        maximum = max(maximum, end)
        max_ends.append(maximum)
    return TimedCues(tuple(items), tuple(starts), tuple(max_ends))


def load_timed_cues(source: Path) -> TimedCues:
    """Build a safe sidecar cue index off-thread. No FFmpeg or receiver activity."""
    source = Path(source)
    if source.suffix.lower() not in _PREVIEW_SUFFIXES:
        raise SubtitleEncodingError("Unsupported timed subtitle preview format")
    raw = _read_regular(source, MAX_SUBTITLE_BYTES + 1)
    if source.suffix.lower() == ".srt":
        data, _encoding = decode_srt(raw, name_language(source))
        text = data.decode("utf-8")
    else:
        text, _encoding = decode_text(raw, name_language(source))
    return _parse_timed_cues(text, source.suffix.lower())


def load_embedded_timed_cues(source: Path, subtitle_index: int) -> TimedCues:
    """Extract one embedded text track with bounded FFmpeg work, off-thread."""
    source = Path(source)
    if isinstance(subtitle_index, bool) or not isinstance(subtitle_index, int) or subtitle_index < 0:
        raise SubtitleEncodingError("Embedded subtitle track index is invalid")
    try:
        info = source.stat()
    except OSError as exc:
        raise SubtitleEncodingError("Embedded subtitle source is unavailable") from exc
    if not stat.S_ISREG(info.st_mode):
        raise SubtitleEncodingError("Embedded subtitle source must be a regular file")
    args = [media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error",
            "-i", str(source), "-map", f"0:s:{subtitle_index}", "-c:s", "srt",
            "-fs", str(MAX_SUBTITLE_BYTES), "-f", "srt", "pipe:1"]
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=15, check=False)
    except FileNotFoundError as exc:
        raise SubtitleEncodingError("FFmpeg is unavailable for embedded subtitle preview") from exc
    except subprocess.TimeoutExpired as exc:
        raise SubtitleEncodingError("Embedded subtitle extraction timed out") from exc
    except OSError as exc:
        raise SubtitleEncodingError("Could not start embedded subtitle extraction") from exc
    if result.returncode != 0 or not result.stdout:
        raise SubtitleEncodingError("Embedded text track could not be extracted")
    if len(result.stdout) >= MAX_SUBTITLE_BYTES:
        raise SubtitleEncodingError("Embedded subtitle preview exceeds 16 MiB")
    try:
        text = result.stdout.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SubtitleEncodingError("FFmpeg returned invalid subtitle text") from exc
    return _parse_timed_cues(text, ".srt")


def cue_at(cues: TimedCues, position: float) -> str:
    """Find the latest active caption, including overlapping forced cues."""
    if isinstance(position, bool) or not isinstance(position, (int, float)):
        return ""
    if not math.isfinite(position) or position < 0:
        return ""
    index = bisect_right(cues.starts, position) - 1
    while index >= 0 and cues.max_ends[index] > position:
        start, end, caption = cues.cues[index]
        if start <= position < end:
            return caption
        index -= 1
    return ""
