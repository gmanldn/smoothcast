"""Plain-language live recovery banner shared by the native and web front pages (#769).

Pure and GTK-free: turns ``StreamWatchdog.status()`` (plus an optional
``buffering_status`` phase) into one small dict both UIs render identically.
Nothing is invented: unmeasured means no banner.
"""
from __future__ import annotations

from typing import Any

_SIDE = {"encoder": "SmoothCast is preparing the picture", "receiver": "The TV is slow to respond"}


def _num(value: Any, whole: bool = False) -> int | float | None:
    """A sane non-negative measurement (an int when ``whole``), else None: no nan, inf, bool or str."""
    return value if type(value) in ((int,) if whole else (int, float)) and 0 <= value < 1e9 else None


def view(status: dict | None, phase: str = "") -> dict:
    """Return ``{"show", "level", "title", "detail", "stage"}``; ``show`` False hides the banner."""
    hidden = {"show": False, "level": "ok", "title": "", "detail": "", "stage": "ok"}
    stage = (status or {}).get("stage", "idle")
    side = (status or {}).get("side", "")
    secs = _num((status or {}).get("stalled_for"))
    used, cap = (_num((status or {}).get(k), True) or 0 for k in ("restarts", "max_restarts"))
    who = _SIDE.get(side, "Playback has paused briefly")
    if stage == "suspect":
        n = f" for {int(secs)}s" if secs is not None else ""
        left = "will restart automatically if it doesn't pick up" if used < cap else "automatic restart already used"
        return {"show": True, "level": "warn", "stage": stage, "title": "Playback is slow",
                "detail": f"{who}{n}; {left}."}
    if stage == "recovering":
        return {"show": True, "level": "info", "stage": stage, "title": "Recovering playback",
                "detail": f"{who}. Restarted the stream automatically (attempt {used} of {cap}); "
                          "it should resume where it stopped."}
    if stage == "exhausted":
        return {"show": True, "level": "error", "stage": stage, "title": "Playback keeps stalling",
                "detail": "Automatic recovery was used up. Press Play to retry, or pick another TV."}
    if phase == "recovering":
        return {"show": True, "level": "info", "stage": "recovering", "title": "Recovering playback",
                "detail": "Please wait."}
    return hidden
