"""Once-per-content probe summary (duration, start, end, chapters) with a disk store (#423, #2071).

``parse_probe`` is pure and works on ffprobe JSON, so container quirks are
testable with fake output. ``MediaIndexStore`` keeps one small JSON file per
opaque content key. The key comes from :func:`content_key`, a thin adapter over
``fingerprint.quick_hash`` (#366); callers and the store treat it as an opaque
string, so another fingerprint scheme can replace the adapter without changes.
No GTK, no threads and no process is started here except in ``run_probe``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import re
import store
import media_probe_facts
import threading
from typing import Callable

SCHEMA = 1
MAX_ENTRIES = 4000
_KEY = re.compile(r"[A-Za-z0-9:_-]{1,96}")


@dataclass(frozen=True)
class MediaSummary:
    """What the cast path and Live pane need to know before playback starts."""

    duration: float                      # seconds of presentable media, > 0
    start: float = 0.0                   # container start offset (first timestamp)
    end: float = 0.0                     # start + duration (end of media on the source clock)
    video_stream: int | None = None      # absolute ffprobe index of the motion video, if any
    chapters: tuple[tuple[float, float, str], ...] = field(default_factory=tuple)
    facts: dict = field(default_factory=dict)  # bounded allowlisted probe evidence

    def to_json(self) -> dict:
        result = {"schema": SCHEMA, "duration": self.duration, "start": self.start,
                  "end": self.end, "video_stream": self.video_stream,
                  "chapters": [list(c) for c in self.chapters]}
        facts = media_probe_facts.extract({"format": self.facts, "streams": self.facts.get("streams")})
        if facts:
            result["facts"] = facts
        return result

    @classmethod
    def from_json(cls, data: object) -> "MediaSummary | None":
        """Validate stored data; anything malformed is a miss, never an exception."""
        try:
            if not isinstance(data, dict) or data.get("schema") != SCHEMA:
                return None
            duration, start, end = (float(data[k]) for k in ("duration", "start", "end"))
            if not all(math.isfinite(v) for v in (duration, start, end)):
                return None
            if duration <= 0 or start < 0 or end < start:
                return None
            stream = data.get("video_stream")
            if stream is not None and (type(stream) is not int or stream < 0):
                return None
            chapters = tuple((float(a), float(b), str(t)[:120])
                             for a, b, t in data.get("chapters") or ())
            raw = data.get("facts")
            facts = (media_probe_facts.extract({"format": raw, "streams": raw.get("streams")})
                     if isinstance(raw, dict) else {})
            return cls(duration, start, end, stream, chapters, facts)
        except (KeyError, TypeError, ValueError, OverflowError):
            return None


def _seconds(raw: object) -> float | None:
    """Positive finite seconds from ffprobe numbers, ``H:MM:SS.ff`` or 'N/A'."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        text = str(raw).strip()
        if ":" in text:
            parts = text.split(":")
            if len(parts) != 3:
                return None
            hours, minutes, seconds = map(float, parts)
            value = hours * 3600 + minutes * 60 + seconds
        else:
            value = float(text)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _motion_video(row: dict) -> bool:
    disposition = row.get("disposition") or {}
    return (row.get("codec_type") == "video" and isinstance(disposition, dict)
            and not disposition.get("attached_pic"))


def _stream_duration(row: dict) -> float | None:
    """Prefer reported seconds, then MKV duration tags, then native clock ticks."""
    tags = row.get("tags") if isinstance(row.get("tags"), dict) else {}
    upper = {str(k).upper(): v for k, v in tags.items()}
    duration = _seconds(row.get("duration")) or _seconds(upper.get("DURATION"))
    if duration:
        return duration
    ticks, base = row.get("duration_ts"), row.get("time_base")
    if (type(ticks) is not int or not 0 < ticks <= 2**63 - 1
            or not isinstance(base, str)
            or not re.fullmatch(r"[1-9][0-9]{0,9}/[1-9][0-9]{0,9}", base)):
        return None
    numerator, denominator = map(int, base.split("/"))
    return ticks * numerator / denominator


def parse_probe(data: object) -> MediaSummary | None:
    """Summarise ffprobe ``-show_format -show_streams -show_chapters`` JSON.

    Quirks handled: ``N/A``/missing format duration (fall back to playable
    stream duration, MKV ``DURATION`` tags or native clock ticks, then chapter
    end); ignore cover art, subtitle and data durations; a start
    offset from the container (MPEG-TS, some MKV remuxes), falling back to the
    motion-video stream; negative or non-finite offsets (treated as 0); cover
    art "video" streams (attached pictures are never the motion video).
    Returns None when no trustworthy positive duration exists.
    """
    if not isinstance(data, dict):
        return None
    fmt = data.get("format") if isinstance(data.get("format"), dict) else {}
    streams = [s for s in (data.get("streams") or []) if isinstance(s, dict)]
    playable = [s for s in streams if s.get("codec_type") == "audio" or _motion_video(s)]
    video = next((s for s in playable if s.get("codec_type") == "video"), None)
    video_index = None
    if video is not None:
        index = video.get("index")
        video_index = index if type(index) is int and index >= 0 else streams.index(video)

    duration = _seconds(fmt.get("duration"))
    if not duration:
        for stream in ([video] if video else []) + [s for s in playable if s is not video]:
            duration = _stream_duration(stream)
            if duration:
                break

    chapters: list[tuple[float, float, str]] = []
    for item in data.get("chapters") or []:
        if not isinstance(item, dict):
            continue
        a, b = _seconds(item.get("start_time")), _seconds(item.get("end_time"))
        if a is None or b is None or b <= a:
            continue
        tags = item.get("tags") if isinstance(item.get("tags"), dict) else {}
        chapters.append((a, b, str(tags.get("title") or "").strip()[:120]))
    chapters.sort(key=lambda c: c[0])

    start = _seconds(fmt.get("start_time"))
    if start is None and video is not None:
        start = _seconds(video.get("start_time"))
    start = start or 0.0
    if not duration and chapters:
        duration = max(0.0, chapters[-1][1] - start)
    if not duration:
        return None
    end = start + duration
    kept = tuple((a, min(b, end), t or f"Chapter {i + 1}")
                 for i, (a, b, t) in enumerate(c for c in chapters if c[0] < end))
    return MediaSummary(duration, start, end, video_index, kept, media_probe_facts.extract(data))


def content_key(path: str | os.PathLike[str], *,
                hasher: Callable[[str], str] | None = None) -> str | None:
    """Opaque cache key for a file's content, or None when it cannot be read.

    Adapter over #366's ``fingerprint.quick_hash``; blocking, so call it from a
    worker. Swap ``hasher`` (or this function) for any other fingerprint scheme.
    """
    if hasher is None:
        import fingerprint
        hasher = fingerprint.quick_hash
    try:
        key = hasher(os.fspath(path))
    except OSError:
        return None
    return key if isinstance(key, str) and _KEY.fullmatch(key) else None


def run_probe(path: str | os.PathLike[str], *, cancel: threading.Event | None = None,
              runner: Callable[..., dict] | None = None,
              index=None, key: str | None = None) -> MediaSummary | None:
    """Probe one local file once (reuses the shared bounded ffprobe runner)."""
    if runner is None:
        from media_probe_runner import _run_ffprobe_json
        runner = _run_ffprobe_json
    data = runner(os.fspath(path), cancel=cancel)
    summary = parse_probe(data)
    if summary is None and index is not None and key is not None and not (
            cancel is not None and cancel.is_set()):
        index.put_facts(key, media_probe_facts.extract(data))
    return summary


def _supplement_facts(primary: dict, secondary: dict) -> dict:
    """Fill absent allowlisted facts, never replace evidence or guess track identity."""
    combined = {**secondary, **primary}
    tags = {**secondary.get("tags", {}), **primary.get("tags", {})}
    if tags:
        combined["tags"] = tags
    # Streams are kept as a complete observation. In particular, rows without
    # explicit indexes cannot safely be matched by order, codec or language.
    return combined


class MediaIndexStore:
    """One JSON file per opaque key, atomic writes, oldest-first eviction."""

    def __init__(self, root: Path | str | None = None, *, max_entries: int = MAX_ENTRIES):
        if root is None:
            import paths
            root = paths.cache_dir() / "media-index"
        self.root = Path(root)
        self.max_entries = max_entries
        self._lock = threading.Lock()

    def _file(self, key: str) -> Path | None:
        return self.root / (key.replace(":", "_") + ".json") if _KEY.fullmatch(key or "") else None

    def get(self, key: str) -> MediaSummary | None:
        target = self._file(key)
        if target is None:
            return None
        try:
            return MediaSummary.from_json(json.loads(target.read_text("utf-8")))
        except (OSError, ValueError):
            return None

    def put(self, key: str, summary: MediaSummary) -> bool:
        target = self._file(key)
        if target is None:
            return False
        with self._lock:
            try:
                import cache_privacy
                cache_privacy.ensure_private_directory(self.root)
                store.replace_bytes(target, json.dumps(summary.to_json()).encode("utf-8"),
                                    durable=False)
                self._evict()
            except OSError:
                return False
        return True

    def _facts_file(self, key: str) -> Path | None:
        target = self._file(key)
        return target.with_suffix(".facts.json") if target is not None else None

    def _read_sidecar(self, key: str) -> dict:
        target = self._facts_file(key)
        if target is None:
            return {}
        try:
            data = json.loads(target.read_text("utf-8"))
            if not isinstance(data, dict) or data.get("schema") != SCHEMA:
                return {}
            raw = data.get("facts")
            return (media_probe_facts.extract({"format": raw, "streams": raw.get("streams")})
                    if isinstance(raw, dict) else {})
        except (OSError, ValueError):
            return {}

    def get_facts(self, key: str) -> dict:
        """Read complementary technical evidence without downgrading a finite summary."""
        summary = self.get(key)
        sidecar = self._read_sidecar(key)
        return _supplement_facts(summary.facts, sidecar) if summary is not None else sidecar

    def put_facts(self, key: str, facts: dict) -> bool:
        """A technical-only sidecar cannot overwrite a concurrent finite timeline."""
        target = self._facts_file(key)
        if target is None or not isinstance(facts, dict):
            return False
        clean = media_probe_facts.extract({"format": facts, "streams": facts.get("streams")})
        if not clean:
            return False
        with self._lock:
            current = self.get_facts(key)
            if _supplement_facts(current, clean) == current:
                return True
            # Preserve earlier partial evidence separately from the authoritative
            # finite timeline, including when the summary is later replaced.
            merged = _supplement_facts(self._read_sidecar(key), clean)
            try:
                import cache_privacy
                cache_privacy.ensure_private_directory(self.root)
                store.replace_bytes(target, json.dumps({"schema": SCHEMA, "facts": merged}).encode("utf-8"),
                                    durable=False)
                self._evict()
                return True
            except OSError:
                return False

    def delete(self, key: str) -> None:
        for target in (self._file(key), self._facts_file(key)):
            if target is not None:
                try:
                    target.unlink()
                except OSError:
                    pass

    def _evict(self) -> None:
        files = []
        for item in self.root.glob("*.json"):
            try:
                files.append((item.stat().st_mtime_ns, item))
            except OSError:
                pass
        for _, item in sorted(files)[:max(0, len(files) - self.max_entries)]:
            try:
                item.unlink()
            except OSError:
                pass
