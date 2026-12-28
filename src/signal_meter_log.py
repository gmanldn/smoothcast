"""GUI-free live audio-signal meter feed shared by the native card and the web page (#3064).

The native meter tick calls ``shared().publish(sample, hint)``; the host browser
reads ``snapshot()``. Values are rounded dBFS clamped to the meter floor. A
reading older than ``STALE_AFTER`` seconds, or ``None``, reads as no signal, so
a stopped or seeking monitor never replays the last level. Nothing here imports
GTK, touches the network or keeps file names.
"""
from __future__ import annotations

import math
import threading
import time

FLOOR_DB = -60.0
CEIL_DB = 6.0
STALE_AFTER = 1.5
MAX_HINT = 120
FIELDS = ("in_l", "in_r", "out_l", "out_r")


def _db(value: object) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return FLOOR_DB
    if math.isnan(number):
        return FLOOR_DB
    return round(max(FLOOR_DB, min(CEIL_DB, number)), 1)


class SignalMeter:
    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._levels: dict | None = None
        self._at = 0.0
        self._hint = ""

    def publish(self, sample: object, hint: str = "") -> None:
        with self._lock:
            if sample is None:
                self._levels = None
                return
            levels = {name: _db(getattr(sample, name, None)) for name in FIELDS}
            levels["master"] = max(levels["out_l"], levels["out_r"])
            levels["gain"] = round(max(-24.0, min(24.0, levels["master"]
                                                  - max(levels["in_l"], levels["in_r"]))), 1)
            self._levels, self._at = levels, self._clock()
            if hint:
                self._hint = " ".join(str(hint).split())[:MAX_HINT]

    def set_hint(self, hint: str) -> None:
        with self._lock:
            self._hint = " ".join(str(hint).split())[:MAX_HINT]

    def snapshot(self) -> dict:
        with self._lock:
            live = self._levels is not None and self._clock() - self._at <= STALE_AFTER
            return {"active": live, "levels": dict(self._levels) if live else None,
                    "hint": self._hint if live else "",
                    "floor": FLOOR_DB, "ceiling": CEIL_DB}


_SHARED = SignalMeter()


def shared() -> SignalMeter:
    return _SHARED
