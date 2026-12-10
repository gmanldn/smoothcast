"""Candidate scene-navigation points for media without usable chapters (#5151). Pure.

Embedded chapters always win. Otherwise sparse, well-spaced strong scene cuts
are used, else uniform time points labelled ``uniform`` (never
presented as scene semantics). Bounded by ``HARD_CAP``; no decoding here.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

HARD_CAP = 48
MIN_SCORE = 0.3


@dataclass(frozen=True)
class Point:
    time: float
    kind: str  # "chapter" | "scene" | "uniform"


def _time(value, duration: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or not 0 <= value < duration:
        return None
    return float(value)


def _cuts(scene_cuts, duration: float) -> list[tuple[float, float]]:
    out = []
    for item in scene_cuts or ():
        try:
            at, score = item
        except (TypeError, ValueError):
            continue
        at = _time(at, duration)
        if at is None or isinstance(score, bool) or not isinstance(score, (int, float)):
            continue
        if math.isfinite(score) and score >= MIN_SCORE:
            out.append((at, float(score)))
    return out


def candidates(duration, chapter_starts=None, scene_cuts=None, max_points: int = 12,
               min_gap: float | None = None) -> list[Point]:
    """Ordered navigation points for a source of ``duration`` seconds."""
    if isinstance(duration, bool) or not isinstance(duration, (int, float)):
        return []
    if not math.isfinite(duration) or duration <= 0:
        return []
    limit = max(1, min(int(max_points) if isinstance(max_points, int) else 12, HARD_CAP))
    chapters = sorted({t for t in (_time(c, duration) for c in chapter_starts or ()) if t is not None})
    if chapters:
        return [Point(t, "chapter") for t in chapters[:HARD_CAP]]
    gap = float(min_gap) if min_gap and min_gap > 0 else duration / (limit * 2)
    chosen: list[Point] = []
    for at, _score in sorted(_cuts(scene_cuts, duration), key=lambda c: (-c[1], c[0])):
        if len(chosen) >= limit:
            break
        if all(abs(at - p.time) >= gap for p in chosen):
            chosen.append(Point(at, "scene"))
    if not chosen:
        count = min(limit, max(2, int(duration // 60) + 1))
        return [Point(duration * i / count, "uniform") for i in range(count)]
    return sorted(chosen, key=lambda p: p.time)
