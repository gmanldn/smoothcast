"""Untrusted SRT/VTT upload validation and session-owned staging.

Split from subtitle_encoding (complexity budget); names are re-exported there.
No GTK or third-party modules.
"""
from __future__ import annotations

import html
import os
from pathlib import Path
import re
import stat
import tempfile
import threading

from subtitle_encoding import SubtitleEncodingError, _clock, _read_regular, decode_srt


MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_UPLOAD_CUES = 20_000
MAX_UPLOAD_CUE_CHARS = 4096
_UPLOAD_SRT_TIME = re.compile(r"([0-9]{1,3}):([0-9]{2}):([0-9]{2})[,.]([0-9]{3})")
_VTT_HEADER_LINE = re.compile(r"[A-Za-z][A-Za-z0-9-]*:[^\n]*")  # "Kind: captions", as YouTube writes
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
        while (line := text.partition("\n")[0]) and "-->" not in line and _VTT_HEADER_LINE.fullmatch(line):
            text = text.partition("\n")[2]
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
        if (not body.strip() or "-->" in body or "<" in body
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


def validate_staged_upload(path: Path) -> None:
    """Require an intact canonical upload before selecting it for a restart."""
    if path.suffix != ".srt":
        raise SubtitleEncodingError("Expected canonical SRT")
    raw = _read_regular(path, MAX_UPLOAD_BYTES + 1)
    if normalize_uploaded_sidecar(raw, ".srt") != raw:
        raise SubtitleEncodingError("Noncanonical uploaded subtitles")
