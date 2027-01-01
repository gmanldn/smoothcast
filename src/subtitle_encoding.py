"""Read-only SRT encoding detection and safe private UTF-8 staging.

Receiver and FFmpeg subtitle paths must reference staged UTF-8 data instead
of assuming that a user-provided .srt is UTF-8. No GTK or third-party modules.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import stat

import store
import subtitle_charset

MAX_SUBTITLE_BYTES = 16 * 1024 * 1024


_FEW = 20        # good letters for each damaged one, before damaged text still counts as UTF-8


class SubtitleEncodingError(ValueError):
    """Subtitle data is unreadable, unsafe or exceeds the staging limit."""


def _mended(data: bytes) -> str | None:
    """Text that is plainly UTF-8, with a mark in place of each damaged letter; None when there are too many."""
    text = data.decode("utf-8", "replace")
    damaged = text.count("\ufffd")
    return text if sum(ch > "\x7f" for ch in text) - damaged >= _FEW * damaged else None


def decode_text(data: bytes, language: str = "") -> tuple[str, str]:
    """Decode subtitle bytes strictly; return the text and detected encoding.

    Explicit BOMs take precedence; a strong NUL-position pattern identifies
    UTF-16 without a BOM. Otherwise prefer strict UTF-8. Anything else is a
    legacy code page: ``subtitle_charset`` recognises the common regional ones
    and keeps Windows-1252 unless another is clearly better. ``language`` is
    an optional ISO 639-2/T hint. Undecodable characters are never replaced,
    except a stray one in text that is plainly UTF-8: editors cut a letter in
    half, and the whole film would go without its subtitles. What DOS programs
    write behind the last line is left out.
    """
    words = data.rstrip(b"\x1a\0")
    if b"\0" not in words[:256]:           # with any in between it is UTF-16, where the last one is half a letter
        data = words
    if data.startswith(b"\xef\xbb\xbf"):
        codec = "utf-8-sig"
    elif data.startswith((b"\xff\xfe", b"\xfe\xff")):
        codec = "utf-16"
    else:
        sample = data[:256]
        even = sample[::2].count(0)
        odd = sample[1::2].count(0)
        if odd >= 4 and odd > even * 4:
            codec = "utf-16-le"
        elif even >= 4 and even > odd * 4:
            codec = "utf-16-be"
        else:
            try:
                return data.decode("utf-8"), "utf-8"
            except UnicodeDecodeError:
                if (mended := _mended(data)) is not None:
                    return mended, "utf-8"
                codec = subtitle_charset.detect(data, language)
    try:
        return data.decode(codec, errors="strict").lstrip("\ufeff"), codec
    except UnicodeError as exc:
        if codec == "utf-8-sig" and (mended := _mended(data[3:])) is not None:
            return mended, codec
        if codec not in subtitle_charset.CODECS or codec == subtitle_charset.DEFAULT:
            raise SubtitleEncodingError("Unsupported or damaged subtitle text encoding") from exc
    try:  # the sample looked regional but the file is not: keep the old reading
        return data.decode(subtitle_charset.DEFAULT, errors="strict"), subtitle_charset.DEFAULT
    except UnicodeError as exc:
        raise SubtitleEncodingError("Unsupported or damaged subtitle text encoding") from exc


def name_language(source: Path) -> str:
    """Language tag near the end of a sidecar name (``Film.ru.srt``), as a detection hint."""
    import language_prefs
    for token in reversed(Path(source).stem.casefold().split(".")[1:][-3:]):
        code = language_prefs.normalize(token)
        if code in subtitle_charset.LANGUAGES:
            return code
    return ""


def decode_srt(data: bytes, language: str = "") -> tuple[bytes, str]:
    """Return validated UTF-8 SRT bytes and detected source encoding (see ``decode_text``)."""
    if not data or len(data) > MAX_SUBTITLE_BYTES:
        raise SubtitleEncodingError("Subtitle file must be between 1 byte and 16 MiB")
    text, codec = decode_text(data, language)
    if not text or "-->" not in text:
        raise SubtitleEncodingError("Subtitle file has no SRT timestamp cues")
    if any(ord(ch) < 32 and ch not in "\t\r\n" for ch in text):
        raise SubtitleEncodingError("Subtitle contains binary/control characters")
    result = text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
    if not result or len(result) > MAX_SUBTITLE_BYTES:
        raise SubtitleEncodingError("Normalised subtitles exceed 16 MiB")
    return result, codec



# Remote uploads have a narrower contract than existing trusted local files.
def _read_regular(source: Path, limit: int) -> bytes:
    # O_NONBLOCK prevents a substituted FIFO from waiting for a writer.
    if source.is_symlink():
        raise SubtitleEncodingError("Subtitle source must be a regular file, not a symlink")
    flags = (os.O_RDONLY | getattr(os, "O_BINARY", 0)
             | getattr(os, "O_CLOEXEC", 0)
             | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(os.open(source, flags), "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise SubtitleEncodingError("Subtitle source must be a regular file")
        if info.st_size == 0 or info.st_size > MAX_SUBTITLE_BYTES:
            raise SubtitleEncodingError("Subtitle file must be between 1 byte and 16 MiB")
        return handle.read(limit)


_PREVIEW_BYTES = 64 * 1024


_CLOCK = re.compile(r"(?:(\d{1,3}):)?(\d{1,2}):(\d{2})[.,](\d{1,3})\Z")


def _cue_time(value: str) -> float | None:
    match = _CLOCK.fullmatch(value.strip())
    if match is None:
        return None
    hours, minutes, seconds, fractional = match.groups()
    minute, second = int(minutes), int(seconds)
    if minute >= 60 or second >= 60:
        return None
    return int(hours or 0) * 3600 + minute * 60 + second + int(fractional.ljust(3, "0")) / 1000


def _whole_characters(raw: bytes) -> bytes:
    """Drop a character cut by the preview read limit (it would decode as the wrong text)."""
    if len(raw) < _PREVIEW_BYTES or raw.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\0" in raw[:256]:
        return raw  # short, or UTF-16 (whole code units are read already)
    line_end = raw.rfind(b"\n")  # never a trail byte in UTF-8 or any legacy code page
    if line_end > 0:
        return raw[:line_end + 1]
    for cut in range(4):
        try:
            raw[:len(raw) - cut].decode("utf-8")
        except UnicodeDecodeError:
            continue
        return raw[:len(raw) - cut]
    return raw  # not UTF-8 (cp1252/UTF-16): leave it to decode_srt


def cue_preview(source: Path) -> str:
    """Return a short plain-text sample from the first supported cue."""
    try:
        raw = _whole_characters(_read_regular(source, _PREVIEW_BYTES))
        if source.suffix.lower() == ".srt":
            raw, _ = decode_srt(raw, name_language(source))
            text = raw.decode("utf-8")
        else:
            text, _ = decode_text(raw, name_language(source))
    except (OSError, UnicodeError, SubtitleEncodingError):
        return ""

    if source.suffix.lower() in {".ass", ".ssa"}:
        match = re.search(r"(?im)^Dialogue:[^\n]*", text)
        cue = match[0].split(",", 9)[-1] if match and match[0].count(",") >= 9 else ""
        cue = re.sub(r"\{[^}]*\}", "", cue).replace(r"\N", " ").replace(r"\n", " ")
    else:
        # Blank-line runs must not be re-scanned from every line start (quadratic).
        match = re.search(r"(?m)^[ \t]*\d[\d:.,]+[ \t]+-->[^\n]*\n([^\n]+)", text)
        cue = match[1] if match else ""
    return " ".join(re.sub(r"<[^>]*>", "", cue).split())[:120]


def _stage_bytes(destination: Path, data: bytes) -> None:
    """Reuse private, complete identical bytes or replace atomically."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        info = destination.lstat()
        if (stat.S_ISREG(info.st_mode) and info.st_size == len(data)
                and (os.name == "nt" or stat.S_IMODE(info.st_mode) == 0o600)
                and _read_regular(destination, MAX_SUBTITLE_BYTES + 1) == data):
            return
    except (OSError, SubtitleEncodingError):
        pass  # missing or invalid cache entry: replace atomically below
    store.replace_bytes(destination, data)


def stage_srt(source: Path, destination: Path) -> tuple[Path, str]:
    """Atomically stage a private, UTF-8 encoded copy; never edit the source."""
    destination = Path(destination)
    try:
        raw = _read_regular(Path(source), MAX_SUBTITLE_BYTES + 1)
        normalised, codec = decode_srt(raw, name_language(Path(source)))
        _stage_bytes(destination, normalised)
        return destination, codec
    except OSError as exc:
        raise SubtitleEncodingError(f"Could not stage SRT captions: {exc}") from exc


def _clock(seconds: float) -> str:
    total = max(0, round(seconds * 1000))
    hours, rest = divmod(total, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    return f"{hours:02d}:{minutes:02d}:{rest // 1000:02d},{rest % 1000:03d}"


def shift_srt_text(text: str, offset: float, speed: float = 1.0) -> str:
    """Re-time SRT cues to a stream that starts at ``offset`` and runs at ``speed``.

    New time is ``(cue - offset) / speed``. Cues ending at or before zero are
    dropped, a cue straddling the start keeps its tail from zero, and the
    remaining cues are renumbered. Offset 0 at speed 1 returns ``text``.
    """
    offset = float(offset) if offset == offset and offset > 0 else 0.0
    speed = float(speed)
    if not (speed == speed and 0 < speed < float("inf")):
        speed = 1.0
    if offset == 0.0 and speed == 1.0:
        return text
    blocks = re.split(r"\n[ \t]*\n", text.replace("\r\n", "\n").replace("\r", "\n").strip("\n"))
    kept: list[str] = []
    for block in blocks:
        lines = block.split("\n")
        marker = next((i for i, line in enumerate(lines[:3]) if "-->" in line), None)
        if marker is None:
            continue
        left, right = lines[marker].split("-->", 1)
        fields = right.split(None, 1)
        start = _cue_time(left)
        end = _cue_time(fields[0]) if fields else None
        if start is None or end is None:
            continue
        end = (end - offset) / speed
        if end <= 0:
            continue
        start = max(0.0, (start - offset) / speed)
        trailer = f" {fields[1]}" if len(fields) > 1 else ""
        timing = f"{_clock(start)} --> {_clock(end)}{trailer}"
        kept.append("\n".join([str(len(kept) + 1), timing, *lines[marker + 1:]]))
    return "\n\n".join(kept) + "\n\n" if kept else ""


def shift_staged_srt(path: Path, offset: float, speed: float = 1.0) -> None:
    """Rewrite a privately staged SRT in place (atomically) for a seeked or sped-up stream."""
    path = Path(path)
    try:
        text = _read_regular(path, MAX_SUBTITLE_BYTES + 1).decode("utf-8")
        shifted = shift_srt_text(text, offset, speed)
        if shifted != text:
            store.replace_bytes(path, shifted.encode("utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise SubtitleEncodingError(f"Could not shift SRT captions: {exc}") from exc


def _text_as_utf8(raw: bytes, source: Path) -> bytes:
    """UTF-8 bytes for ASS/SSA/WebVTT text saved in UTF-16 or a legacy code page.

    FFmpeg and receivers read these formats as UTF-8 only. Valid UTF-8 is
    returned untouched; text that cannot be decoded is left as it was.
    """
    try:
        raw.decode("utf-8")
        return raw
    except UnicodeDecodeError:
        pass
    try:
        text, _codec = decode_text(raw, name_language(source))
    except SubtitleEncodingError:
        return raw
    if any(ord(ch) < 32 and ch not in "\t\r\n" for ch in text):
        return raw  # binary, not text in another encoding
    return text.encode("utf-8")


def stage_raw(source: Path, destination: Path) -> Path:
    """Stage non-SRT captions with bounded regular-file reads.

    Bytes are kept as they are, except that ASS/SSA/WebVTT text in UTF-16 or
    a legacy code page is staged as UTF-8 (see ``decode_text``).
    """
    destination = Path(destination)
    try:
        raw = _read_regular(Path(source), MAX_SUBTITLE_BYTES + 1)
        if not raw or len(raw) > MAX_SUBTITLE_BYTES:
            raise SubtitleEncodingError("Subtitle file must be between 1 byte and 16 MiB")
        if Path(source).suffix.lower() in {".ass", ".ssa", ".vtt"}:
            raw = _text_as_utf8(raw, Path(source))
        _stage_bytes(destination, raw)
        return destination
    except OSError as exc:
        raise SubtitleEncodingError(f"Could not stage subtitles: {exc}") from exc


_LAZY = {
    "subtitle_upload": ("MAX_UPLOAD_BYTES", "MAX_UPLOAD_CUES", "MAX_UPLOAD_CUE_CHARS",
                        "normalize_uploaded_sidecar", "stage_uploaded_sidecar",
                        "validate_staged_upload",
                        "CastSidecars"),
    "subtitle_cues": ("TimedCues", "_parse_timed_cues", "load_timed_cues",
                      "load_embedded_timed_cues", "cue_at"),
}


def __getattr__(name: str):
    """Lazy re-export of split-out names (the new modules import this one)."""
    import importlib
    for module, names in _LAZY.items():
        if name in names:
            return getattr(importlib.import_module(module), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
