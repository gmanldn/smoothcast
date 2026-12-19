"""Small, privacy-safe activity feed shared by the native and web front pages (#769).

``ActivityFeed.observe(snapshot)`` turns status *changes* into short plain-language
lines (idempotent for an unchanged snapshot, so any number of pollers is safe).
``note`` records one-off events (commands). Lines with a ``key`` update in place so
progress ("Receiving 42%") rewrites one row instead of flooding the log.
No paths, addresses or exception text: only titles, names, stages and percentages.
"""
from __future__ import annotations

import math
import threading
import time
from collections import deque

MAX_LINES = 60
_LEVELS = frozenset({"info", "ok", "warn", "error"})
_STAGES = {
    "receiving": "Receiving", "buffering": "Buffering to start casting",
    "verifying": "Checking", "submitting": "Handing over", "awaiting_acceptance": "Waiting for the host",
}


def _pct(received: object, size: object) -> int | None:
    try:
        r, s = float(received), float(size)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):  # float(10**400) overflows
        return None
    if not (math.isfinite(r) and math.isfinite(s)) or s <= 0:
        return None
    return max(0, min(100, int(r * 100 / s)))


class ActivityFeed:
    def __init__(self, clock=time.time, limit: int = MAX_LINES) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._lines: deque[dict] = deque(maxlen=limit)
        self._seen: dict[str, str] = {}
        self._last: tuple = ()
        self._seq = 0

    def _put(self, level: str, text: str, key: str | None = None) -> None:
        level = level if level in _LEVELS else "info"
        text = " ".join(str(text).split())[:140]
        if not text:
            return
        if key:
            for line in reversed(self._lines):
                if line.get("key") == key:
                    if line["text"] != text or line["level"] != level:
                        line.update(text=text, level=level, at=self._clock(), seq=self._next())
                    return
        self._lines.append({"at": self._clock(), "level": level, "text": text, "key": key, "seq": self._next()})

    def _next(self) -> int:
        self._seq += 1
        return self._seq

    def clear(self) -> None:
        """Drop the visible lines; the next change still logs (the signature is kept)."""
        with self._lock:
            self._lines.clear()
            self._seen.clear()

    def note(self, text: str, level: str = "info", key: str | None = None) -> None:
        with self._lock:
            self._put(level, text, key)

    def observe(self, snap: dict) -> None:
        with self._lock:
            title = str(snap.get("title") or "")[:80]
            state = str(snap.get("state") or "")
            raw_rec, raw_tx = snap.get("recovery"), snap.get("transfers")
            rec: dict = raw_rec if isinstance(raw_rec, dict) else {}
            transfers: list = raw_tx if isinstance(raw_tx, list) else []
            sig = (title, state, rec.get("stage"), rec.get("detail"),
                   tuple((t.get("id"), t.get("stage"), _pct(t.get("received"), t.get("size")))
                         for t in transfers if isinstance(t, dict)))
            if sig == self._last:
                return
            prev, self._last = self._last, sig
            if not prev or prev[0] != title and title:
                if title:
                    self._put("info", f"Now playing “{title}”", "title")
            if not prev or prev[1] != state:
                if state:
                    self._put("info", f"Player is {state.lower()}", "state")
            stage = rec.get("stage")
            if not prev or prev[2] != stage or prev[3] != rec.get("detail"):
                if stage in {"suspect", "recovering", "exhausted"}:
                    level = "error" if stage == "exhausted" else "warn"
                    self._put(level, f"{rec.get('title', 'Recovering')}: {rec.get('detail', '')}".strip(": "), "recovery")
                elif prev and prev[2] in {"suspect", "recovering", "exhausted"}:
                    self._put("ok", "Playback recovered", "recovery")
            for t in transfers:
                if not isinstance(t, dict) or not t.get("id"):
                    continue
                name = str(t.get("title") or "media")[:60]
                label = _STAGES.get(str(t.get("stage")), "Working on")
                pct = _pct(t.get("received"), t.get("size"))
                tail = f" {pct}%" if pct is not None and t.get("stage") in {"receiving", "buffering"} else ""
                self._put("info", f"{label} “{name}”{tail}", f"tx:{t['id']}")

    def snapshot(self, since: int = 0) -> list[dict]:
        with self._lock:
            return [{k: v for k, v in line.items() if k != "key"} for line in self._lines
                    if line["seq"] > since]
