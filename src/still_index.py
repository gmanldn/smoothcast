"""Time-indexed scrub stills on disk, keyed by opaque content key (#2071, #423).

Layout: ``<root>/<key>/<milliseconds>.jpg`` plus ``index.json`` (the plan).
The directory listing is the index; ``lookup`` returns the nearest still, so the
Live pane scrub preview answers instantly without decoding. The whole store is
size-capped; eviction removes least-recently-used keys, never protected ones
(queued or playing items). Pure stdlib; the decoder is injected (default wraps
``screenshot.preview_frame`` at low priority).
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import shutil
import store
import threading
from typing import Callable, Iterable

# Density constants (owner decision): one still every STEP_SECONDS for short
# items, thinning so a long film never exceeds MAX_STILLS.
STEP_SECONDS = 5.0
# Three hours at full five-second density; exceptional durations thin gracefully.
MAX_STILLS = 2160
MAX_JPEG_BYTES = 256 * 1024
DEFAULT_CAP_BYTES = 256 * 1024 * 1024
_KEY = re.compile(r"[A-Za-z0-9:_-]{1,96}")
_STILL = re.compile(r"(\d{1,9})\.jpg")


def plan(duration: float) -> tuple[float, tuple[float, ...]]:
    """Adaptive (step, times): every 5 s, thinned beyond three hours."""
    if not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration <= 0:
        return STEP_SECONDS, ()
    step = max(STEP_SECONDS, duration / MAX_STILLS)
    times = tuple(round(i * step, 3) for i in range(MAX_STILLS) if i * step < duration)
    return step, times


def coarse_first(times: Iterable[float]) -> list[float]:
    """Order so the whole timeline is covered early: every 8th, 4th, 2nd, rest."""
    seq = list(times)
    order: list[int] = []
    seen: set[int] = set()
    for stride in (8, 4, 2, 1):
        for i in range(0, len(seq), stride):
            if i not in seen:
                seen.add(i)
                order.append(i)
    return [seq[i] for i in order]


def _step_or_default(step: object) -> float:
    """A stored plan step if it is a real positive finite number, else the default."""
    if isinstance(step, (int, float)) and not isinstance(step, bool) and math.isfinite(step) and step > 0:
        return float(step)
    return STEP_SECONDS


def valid_jpeg(image: object) -> bool:
    return (isinstance(image, bytes) and 4 <= len(image) <= MAX_JPEG_BYTES
            and image.startswith(b"\xff\xd8") and image.endswith(b"\xff\xd9"))


def default_decoder(path: str, video_stream: int, position: float) -> bytes:
    from screenshot import preview_frame

    return preview_frame(Path(path), position, timeout=20, fast=True, nice=15,
                         video_stream_index=video_stream)


class StillStore:
    def __init__(self, root: Path | str | None = None, *, cap_bytes: int = DEFAULT_CAP_BYTES):
        if root is None:
            import paths
            root = paths.cache_dir() / "scrub-stills"
        self.root = Path(root)
        self.cap_bytes = cap_bytes
        self._lock = threading.Lock()

    def _dir(self, key: str) -> Path | None:
        return self.root / key.replace(":", "_") if isinstance(key, str) and _KEY.fullmatch(key) else None

    def _times(self, directory: Path) -> list[tuple[float, Path]]:
        found = []
        try:
            for item in directory.iterdir():
                match = _STILL.fullmatch(item.name)
                if match:
                    found.append((int(match.group(1)) / 1000.0, item))
        except OSError:
            pass
        return sorted(found)

    def put(self, key: str, position: float, jpeg: bytes, *, step: float | None = None,
            duration: float | None = None) -> bool:
        directory = self._dir(key)
        if (directory is None or not valid_jpeg(jpeg) or not isinstance(position, (int, float))
                or not math.isfinite(position) or position < 0):
            return False
        target = directory / f"{int(round(position * 1000))}.jpg"
        with self._lock:
            try:
                directory.mkdir(parents=True, exist_ok=True)
                if step is not None and duration is not None:
                    meta = directory / "index.json"
                    plan_meta = {"step": step, "duration": duration}
                    if self.meta(key) != plan_meta:
                        # Upgrades reuse old JPEGs but publish the new density.
                        store.replace_bytes(meta, json.dumps(plan_meta).encode("utf-8"), durable=False)
                store.replace_bytes(target, jpeg, durable=False)
            except OSError:
                return False
        return True

    def have(self, key: str) -> set[float]:
        directory = self._dir(key)
        return {t for t, _ in self._times(directory)} if directory else set()

    def lookup(self, key: str, position: float, *, tolerance: float | None = None) -> tuple[float, bytes] | None:
        """Nearest stored still at or before-or-after ``position`` within tolerance.

        Default tolerance is the planned step (a still always lies within it
        once the index is complete). Touches the key directory for LRU.
        """
        directory = self._dir(key)
        if (directory is None or not isinstance(position, (int, float))
                or not math.isfinite(position) or position < 0):
            return None
        stills = self._times(directory)
        if not stills:
            return None
        if tolerance is None:
            tolerance = _step_or_default(self.meta(key).get("step"))
        when, item = min(stills, key=lambda s: abs(s[0] - position))
        if abs(when - position) > tolerance:
            return None
        try:
            data = item.read_bytes()
            os.utime(directory, None)
        except OSError:
            return None
        return (when, data) if valid_jpeg(data) else None

    def meta(self, key: str) -> dict:
        directory = self._dir(key)
        try:
            data = json.loads((directory / "index.json").read_text("utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError, TypeError, AttributeError, RecursionError):
            return {}

    def progress(self, key: str, duration: float) -> tuple[int, int]:
        """(stills present, stills planned) for status display."""
        times = plan(duration)[1]
        have = self.have(key)
        return sum(1 for t in times if t in have), len(times)

    def delete(self, key: str) -> None:
        directory = self._dir(key)
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)

    def size(self) -> int:
        total = 0
        try:
            for directory in self.root.iterdir():
                for item in directory.iterdir():
                    try:
                        total += item.stat().st_size
                    except OSError:
                        pass
        except OSError:
            pass
        return total

    def evict(self, protect: Iterable[str] = ()) -> int:
        """Drop least-recently-used keys until under the cap; returns keys removed."""
        keep = {d.name for d in (self._dir(k) for k in protect) if d is not None}
        with self._lock:
            entries = []
            try:
                for directory in self.root.iterdir():
                    if not directory.is_dir():
                        continue
                    size = sum(f.stat().st_size for f in directory.iterdir() if f.is_file())
                    entries.append((directory.stat().st_mtime_ns, directory, size))
            except OSError:
                return 0
            total = sum(e[2] for e in entries)
            removed = 0
            for _, directory, size in sorted(entries, key=lambda e: e[0]):
                if total <= self.cap_bytes:
                    break
                if directory.name in keep:
                    continue
                shutil.rmtree(directory, ignore_errors=True)
                total -= size
                removed += 1
            return removed


def build(store: StillStore, key: str, path: str, duration: float, video_stream: int, *,
          decoder: Callable[[str, int, float], bytes] = default_decoder,
          cancelled: Callable[[], bool] = lambda: False,
          pause: Callable[[], bool] = lambda: False) -> str:
    """Generate the missing stills coarse-first. Returns 'done', 'cancelled',
    'paused' (resume later; nothing is lost) or 'failed' (3 straight failures).

    Existing stills are skipped, so a restart resumes where it stopped.
    """
    step, times = plan(duration)
    if not times:
        return "failed"
    have = store.have(key)
    failures = 0
    for position in coarse_first(times):
        if position in have:
            continue
        if cancelled():
            return "cancelled"
        if pause():
            return "paused"
        try:
            image = decoder(path, video_stream, position)
        except Exception:  # noqa: BLE001 - one bad frame must not stop the index
            image = None
        if store.put(key, position, image, step=step, duration=duration):
            failures = 0
        else:
            failures += 1
            if failures >= 3:
                return "failed"
    return "done"
