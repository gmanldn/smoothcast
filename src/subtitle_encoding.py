"""Read-only SRT encoding detection and safe private UTF-8 staging.

Receiver and FFmpeg subtitle paths must reference staged UTF-8 data instead
of assuming that a user-provided .srt is UTF-8. No GTK or third-party modules.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
import html
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import threading
import media_tools
import store

MAX_SUBTITLE_BYTES = 16 * 1024 * 1024


class SubtitleEncodingError(ValueError):
    """Subtitle data is unreadable, unsafe or exceeds the staging limit."""


def decode_srt(data: bytes) -> tuple[bytes, str]:
    """Return validated UTF-8 SRT bytes and detected source encoding.

    Explicit BOMs take precedence; a strong NUL-position pattern identifies
    UTF-16 without a BOM. Otherwise prefer strict UTF-8, falling back to the
    common Windows-1252 encoding only when UTF-8 decoding fails. Do not
    silently replace undecodable characters.
    """
    if not data or len(data) > MAX_SUBTITLE_BYTES:
        raise SubtitleEncodingError("Subtitle file must be between 1 byte and 16 MiB")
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
                data.decode("utf-8")
            except UnicodeDecodeError:
                codec = "cp1252"
            else:
                codec = "utf-8"
    try:
        text = data.decode(codec, errors="strict").lstrip("\ufeff")
    except UnicodeError as exc:
        raise SubtitleEncodingError("Unsupported or damaged SRT text encoding") from exc
    if not text or "-->" not in text:
        raise SubtitleEncodingError("Subtitle file has no SRT timestamp cues")
    if any(ord(ch) < 32 and ch not in "\t\r\n" for ch in text):
        raise SubtitleEncodingError("Subtitle contains binary/control characters")
    result = text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
    if not result or len(result) > MAX_SUBTITLE_BYTES:
        raise SubtitleEncodingError("Normalised subtitles exceed 16 MiB")
    return result, codec



# Remote uploads have a narrower contract than existing trusted local files.
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_UPLOAD_CUES = 20_000
MAX_UPLOAD_CUE_CHARS = 4096
_UPLOAD_SRT_TIME = re.compile(r"([0-9]{2,3}):([0-9]{2}):([0-9]{2}),([0-9]{3})")
_UPLOAD_VTT_TIME = re.compile(r"(?:([0-9]{2,3}):)?([0-9]{2}):([0-9]{2})\.([0-9]{3})")


def _upload_time(value: str, pattern: re.Pattern) -> int:
    match = pattern.fullmatch(value)
    if match is None:
        raise SubtitleEncodingError("Invalid subtitle timestamp")
    hours, minutes, seconds, millis = (int(part or 0) for part in match.groups())
    if minutes >= 60 or seconds >= 60:
        raise SubtitleEncodingError("Invalid subtitle timestamp")
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + millis


def normalize_uploaded_sidecar(data: bytes, suffix: str) -> bytes:
    """Validate untrusted SRT/VTT and return canonical, plain UTF-8 SRT.

    No paths, network, markup, external resources or FFmpeg execution. VTT
    positioning/style metadata is deliberately not imported from remote files.
    Reject the entire file on malformed cues, never silently attach a subset.
    Existing trusted local-file staging retains its original behavior.
    """
    if type(data) is not bytes or not 0 < len(data) <= MAX_UPLOAD_BYTES:
        raise SubtitleEncodingError("Subtitle upload must be between 1 byte and 5 MiB")
    if suffix == ".srt":
        raw, _ = decode_srt(data)
        text = raw.decode("utf-8")
        pattern = _UPLOAD_SRT_TIME
    elif suffix == ".vtt":
        try:
            text = data.decode("utf-8-sig")
        except UnicodeError as exc:
            raise SubtitleEncodingError("WebVTT must be UTF-8") from exc
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        pattern = _UPLOAD_VTT_TIME
        header, separator, text = text.partition("\n")
        if not separator or not re.fullmatch(r"WEBVTT(?:[ \t][^\n]*)?", header):
            raise SubtitleEncodingError("Missing WebVTT header")
        if not text.startswith("\n"):
            raise SubtitleEncodingError("WebVTT header must end with a blank line")
    else:
        raise SubtitleEncodingError("Only SRT and WebVTT uploads are supported")
    if any((ord(ch) < 32 and ch not in "\t\n") or 127 <= ord(ch) <= 159 for ch in text):
        raise SubtitleEncodingError("Subtitle upload contains control characters")

    blocks = re.split(r"\n[ \t]*\n+", text.strip(" \t\n"))
    output: list[str] = []
    for block in blocks:
        lines = block.split("\n")
        # Optional numeric SRT index or a single WebVTT cue identifier.
        if len(lines) >= 3 and "-->" not in lines[0]:
            if suffix == ".srt" and not re.fullmatch(r"[0-9]{1,9}", lines[0].strip()):
                raise SubtitleEncodingError("Invalid SRT cue identifier")
            if suffix == ".vtt" and re.match(r"^(?:NOTE(?:[ \t]|$)|STYLE$|REGION$)", lines[0]):
                raise SubtitleEncodingError("WebVTT metadata blocks are not supported for uploads")
            lines = lines[1:]
        if len(lines) < 2 or lines[0].count("-->") != 1:
            raise SubtitleEncodingError("Subtitle upload has an invalid cue")
        left, right = lines[0].split("-->")
        fields = right.split()
        if not fields:
            raise SubtitleEncodingError("Subtitle upload has an invalid cue")
        if suffix == ".srt" and len(fields) != 1:
            raise SubtitleEncodingError("SRT cue settings are not supported for uploads")
        start, end = _upload_time(left.strip(), pattern), _upload_time(fields[0], pattern)
        if end <= start:
            raise SubtitleEncodingError("Subtitle cue ends before or at its start")
        body = "\n".join(lines[1:])
        if not body.strip() or len(body) > MAX_UPLOAD_CUE_CHARS or "-->" in body:
            raise SubtitleEncodingError("Subtitle cue text is invalid or too large")
        # Do not interpret uploaded styling. Strip HTML-like tags and ASS
        # overrides, including after entity decoding; retain ordinary Unicode.
        body = html.unescape(body)
        body = re.sub(r"<[^<>\n]*>|\{[^{}\n]*\}", "", body)
        body = "\n".join(line.strip(" \t") for line in body.split("\n"))
        if (not body.strip() or "-->" in body or "<" in body or ">" in body
                or "{" in body or "}" in body or html.unescape(body) != body
                or any(not line.strip() for line in body.split("\n"))
                or any((ord(ch) < 32 and ch not in "\t\n") or 127 <= ord(ch) <= 159 for ch in body)):
            raise SubtitleEncodingError("Subtitle cue contains unsupported markup")
        if len(output) >= MAX_UPLOAD_CUES:
            raise SubtitleEncodingError("Subtitle upload has too many cues")
        output.append(f"{len(output) + 1}\n{_clock(start / 1000)} --> {_clock(end / 1000)}\n{body}")
    result = ("\n\n".join(output) + "\n\n").encode("utf-8")
    if not output or len(result) > MAX_UPLOAD_BYTES:
        raise SubtitleEncodingError("Normalised subtitle upload is empty or too large")
    return result


def stage_uploaded_sidecar(data: bytes, suffix: str, directory: Path) -> Path:
    """Create a private, uniquely named canonical SRT in an owner-managed directory.

    The caller must supply an existing private directory, never a client path,
    and own its lifetime through restart, replacement, failure and teardown.
    Validation precedes file creation. No client filename is used.
    """
    normalized = normalize_uploaded_sidecar(data, suffix)
    directory = Path(directory)
    path = None
    try:
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or (
                os.name != "nt" and stat.S_IMODE(info.st_mode) & 0o077):
            raise SubtitleEncodingError("Subtitle upload storage is not private")
        with tempfile.NamedTemporaryFile(mode="wb", prefix="caption-", suffix=".srt",
                                         dir=directory, delete=False) as handle:
            path = Path(handle.name)
            handle.write(normalized)
            handle.flush()
            os.fsync(handle.fileno())
        return path
    except OSError as exc:
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise SubtitleEncodingError("Could not stage subtitle upload") from exc


class CastSidecars:
    """Session-owned upload lifetime: one active and one pending subtitle.

    A stop invalidates an in-flight stage without waiting for disk I/O. Only
    internally generated paths are ever removed. Restart explicitly retains
    the selected path; normal teardown retains nothing. No client paths or
    credentials enter this object.
    """

    def __init__(self, root: Path):
        self._root = Path(root)
        self._lock = threading.Lock()
        self._epoch = 0
        self._staging = False
        self._pending: Path | None = None
        self._active: Path | None = None

    @staticmethod
    def _remove(path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
            path.parent.rmdir()
        except OSError:
            # Never mask a playback failure or remove unrelated directory data.
            pass

    def stage(self, data: bytes, suffix: str) -> Path:
        with self._lock:
            if self._staging or self._pending is not None:
                raise SubtitleEncodingError("A subtitle selection is already pending")
            self._staging = True
            epoch = self._epoch
        directory = None
        path = None
        published = False
        try:
            self._root.mkdir(parents=True, exist_ok=True, mode=0o700)
            info = self._root.lstat()
            if not stat.S_ISDIR(info.st_mode) or (
                    os.name != "nt" and stat.S_IMODE(info.st_mode) & 0o077):
                raise SubtitleEncodingError("Subtitle upload storage is not private")
            directory = Path(tempfile.mkdtemp(prefix="cast-caption-", dir=self._root))
            path = stage_uploaded_sidecar(data, suffix, directory)
            with self._lock:
                if epoch != self._epoch:
                    raise SubtitleEncodingError("Playback changed during subtitle preparation")
                self._pending = path
                published = True
            return path
        finally:
            if not published:
                if path is not None:
                    self._remove(path)
                elif directory is not None:
                    try:
                        directory.rmdir()
                    except OSError:
                        pass
            with self._lock:
                self._staging = False

    def owns(self, path: Path | None) -> bool:
        with self._lock:
            return path is not None and path in (self._pending, self._active)

    def retain(self, path: Path | None = None) -> None:
        """After receiver teardown, retire every owned file except this choice."""
        with self._lock:
            if path is not None and path not in (self._pending, self._active):
                raise SubtitleEncodingError("Subtitle selection is no longer owned")
            retired = [p for p in (self._pending, self._active)
                       if p is not None and p != path]
            self._epoch += 1
            self._active, self._pending = path, None
        for old in retired:
            self._remove(old)

    def discard_pending(self, path: Path) -> None:
        with self._lock:
            if self._pending != path:
                return
            self._pending = None
        self._remove(path)

    def discard_active(self, path: Path) -> None:
        with self._lock:
            if self._active != path:
                return
            self._active = None
        self._remove(path)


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


def validate_staged_upload(path: Path) -> None:
    """Require an intact canonical upload before selecting it for a restart."""
    if path.suffix != ".srt":
        raise SubtitleEncodingError("Expected canonical SRT")
    raw = _read_regular(path, MAX_UPLOAD_BYTES + 1)
    if normalize_uploaded_sidecar(raw, ".srt") != raw:
        raise SubtitleEncodingError("Noncanonical uploaded subtitles")


def _whole_characters(raw: bytes) -> bytes:
    """Drop a UTF-8 character cut by the preview read limit (it would read as cp1252)."""
    if len(raw) < _PREVIEW_BYTES or raw.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\0" in raw[:256]:
        return raw  # short, or UTF-16 (whole code units are read already)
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
            raw, _ = decode_srt(raw)
        text = raw.decode("utf-8-sig")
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
        normalised, codec = decode_srt(raw)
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


def stage_raw(source: Path, destination: Path) -> Path:
    """Stage non-SRT captions unchanged, with bounded regular-file reads."""
    destination = Path(destination)
    try:
        raw = _read_regular(Path(source), MAX_SUBTITLE_BYTES + 1)
        if not raw or len(raw) > MAX_SUBTITLE_BYTES:
            raise SubtitleEncodingError("Subtitle file must be between 1 byte and 16 MiB")
        _stage_bytes(destination, raw)
        return destination
    except OSError as exc:
        raise SubtitleEncodingError(f"Could not stage subtitles: {exc}") from exc


# Scrub-time sidecar previews are parsed once in a worker, never on GTK motion.
# A compact immutable index makes every subsequent cue lookup logarithmic.
_CLOCK = re.compile(r"(?:(\d{1,3}):)?(\d{1,2}):(\d{2})[.,](\d{1,3})\Z")
_ASS_FORMAT = ("layer", "start", "end", "style", "name",
               "marginl", "marginr", "marginv", "effect", "text")
_PREVIEW_SUFFIXES = frozenset({".srt", ".vtt", ".ass", ".ssa"})


@dataclass(frozen=True)
class TimedCues:
    cues: tuple[tuple[float, float, str], ...] = ()
    starts: tuple[float, ...] = ()
    max_ends: tuple[float, ...] = ()


def _cue_time(value: str) -> float | None:
    match = _CLOCK.fullmatch(value.strip())
    if match is None:
        return None
    hours, minutes, seconds, fractional = match.groups()
    minute, second = int(minutes), int(seconds)
    if minute >= 60 or second >= 60:
        return None
    return int(hours or 0) * 3600 + minute * 60 + second + int(fractional.ljust(3, "0")) / 1000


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
        data, _encoding = decode_srt(raw)
        text = data.decode("utf-8")
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1252")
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
