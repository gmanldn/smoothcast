"""GTK-free playback decisions for the cast session (#2007 step 2).

``cast_session`` made these choices inline on the window: which queue item
``next``/``previous`` play, how a finished cast continues, the speed clamp, and
the failed-attempt memory the recovery planner reads. They are pure, so a
headless owner shares them. The window keeps every side effect (casting,
toasts, timers). Nothing here imports ``gi``.
"""
from __future__ import annotations

from dataclasses import dataclass
import pathlib
from typing import Sequence

import playback_state

MIN_SPEED = 0.05
MAX_SPEED = 40.0
ATTEMPT_HISTORY = 16   # the recovery planner never re-offers a failed (receiver, mode)


def clamp_speed(speed: object) -> float:
    return max(MIN_SPEED, min(MAX_SPEED, float(speed)))


def next_target(queue: Sequence[str], now_playing: str | None) -> pathlib.Path | None:
    """The queue item after the current one, or None at the end or off-queue."""
    if now_playing in queue:
        index = queue.index(now_playing)
        if index + 1 < len(queue):
            return pathlib.Path(queue[index + 1])
    return None


@dataclass(frozen=True)
class PrevPlan:
    """``path`` plays the previous item; else ``restart`` rewinds the current one."""

    path: pathlib.Path | None = None
    restart: bool = False


def prev_plan(queue: Sequence[str], now_playing: str | None) -> PrevPlan:
    if now_playing in queue:
        index = queue.index(now_playing)
        if index > 0:
            return PrevPlan(path=pathlib.Path(queue[index - 1]))
    return PrevPlan(restart=bool(now_playing))


@dataclass(frozen=True)
class FinishPlan:
    """What follows a finished cast: ``next_path`` plus its toast, or nothing."""

    next_path: pathlib.Path | None = None
    toast: str | None = None


def finish_plan(item: str | None, queue: Sequence[str], *, repeat_current: bool,
                auto_next: bool, repeat_all: bool,
                successor: str | None = None) -> FinishPlan:
    following = playback_state.next_media(
        item, list(queue), repeat_current=repeat_current,
        auto_next=auto_next, repeat_all=repeat_all, successor=successor)
    if not following:
        return FinishPlan()
    next_path = pathlib.Path(following)
    return FinishPlan(next_path, f"Repeating: {next_path.name}" if following == item
                      else f"Up next: {next_path.name}")


def record_attempt(tried: Sequence[tuple], device: str, mode: str) -> list[tuple]:
    """Failed (receiver, mode) history, newest last, at most ``ATTEMPT_HISTORY``."""
    return [*tried[-(ATTEMPT_HISTORY - 1):], (device, mode)]
