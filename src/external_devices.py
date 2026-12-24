"""What each observed receiver itself reports, one short-lived row per device (#8567).

A memory-only table fed from the reads ``ExternalWatch`` already makes: no extra
receiver or network I/O, nothing stored or logged, no control flags. A row leaves
when its receiver reports nothing, is retired by discovery, or is not re-read
within ``TTL``. Rows are for the host's own browser only; ``portal`` removes them
from guest documents.
"""
from __future__ import annotations

import itertools
import re
import threading
from collections.abc import Callable

import cast_first_paint
import castctl
import playback_state

# The slowest refresh is the secondary sweep: eight observers, one per 5 s idle tick.
TTL = 45.0
MAX_DEVICES = 16
HEARTBEAT = 5.0  # unchanged rows are republished this often, so the page can date them
UNNAMED = "External device"
_STATES = {"PLAYING": "playing", "PAUSED": "paused", "BUFFERING": "buffering"}
_ADDRESS = re.compile(r"(?:\d{1,3}\.){3}\d{1,3}|(?:[0-9a-fA-F]{0,4}:){2,}[0-9a-fA-F]{0,4}")


def _label(label: str, key: str) -> str:
    text = str(label or "").strip()
    if not text or text == key or _ADDRESS.search(text):
        return UNNAMED  # never publish an address as a name
    return text[:120]


def reported_app_presence(info, label: str) -> dict | None:
    """Recognised receiver app is open, not evidence of media playback."""
    if not isinstance(info, dict) or castctl.player_state(info) not in {"IDLE", "UNKNOWN"}:
        return None
    if info.get("is_stand_by") is True or info.get("is_active_input") is False:
        return None
    app_id = info.get("app_id")
    if not isinstance(app_id, str) or not 0 < len(app_id) <= 128 or not app_id.isprintable():
        return None
    from external_media_harvest import _reported_provider
    if not _reported_provider(info):
        return None
    return {"app": info["display_name"].strip()[:80],
            "receiver": label[:120], "provenance": "receiver_app",
            "playback_confirmed": False}


def reported(info: object, label: str) -> dict | None:
    """App, activity and title exactly as the receiver reports them, or None."""
    if not isinstance(info, dict):
        return None
    state = _STATES.get(castctl.player_state(info))
    if state is None:
        presence = reported_app_presence(info, label)
        if presence is None:
            return None
        return {"app": presence["app"], "status": "app_open", "title": None,
                "provenance": "receiver_app"}
    app = info.get("display_name")
    app = app.strip()[:80] if isinstance(app, str) and app.strip() else None
    title = cast_first_paint.choose_title(None, playback_state._external_title(info), own=False,
                                          names=(app, label))
    return {"app": app, "status": state, "title": title[:256] or None,
            "provenance": "receiver_session"}


class ExternalDevices:
    """Thread-safe: the watch loop and its one background read both feed it."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._rows: dict[str, tuple[int, float, str, dict]] = {}  # key -> id, seen, label, facts
        self._ids = itertools.count(1)  # opaque: a row id says nothing about the address
        self._changed = False
        self._announced = clock()

    def record(self, key: str, label: str, info: object, *, own_content: str | None = None) -> None:
        """One status read of ``key``. Our own stream and empty reports remove the row."""
        facts = reported(info, label)
        if facts is not None and own_content is not None and info.get("content_id") == own_content:
            facts = None
        if facts is None:
            self.forget(key)
            return
        with self._lock:
            previous = self._rows.get(key)
            if previous is None and len(self._rows) >= MAX_DEVICES:
                return
            number = previous[0] if previous else next(self._ids)
            name = _label(label, key)
            self._changed |= previous is None or (previous[2], previous[3]) != (name, facts)
            self._rows[key] = (number, self._clock(), name, facts)

    def forget(self, key: str) -> None:
        with self._lock:
            self._changed |= self._rows.pop(key, None) is not None

    def keys(self) -> list[str]:
        with self._lock:
            return list(self._rows)

    def clear(self) -> None:
        with self._lock:
            self._changed |= bool(self._rows)
            self._rows.clear()

    def _prune(self, now: float) -> None:
        for key, row in list(self._rows.items()):
            if not 0 <= now - row[1] < TTL:
                del self._rows[key]
                self._changed = True

    def pending(self) -> bool:
        """True when the room must republish: a row changed or left, or the heartbeat is due."""
        with self._lock:
            now = self._clock()
            self._prune(now)
            due = self._changed or bool(self._rows) and now - self._announced >= HEARTBEAT
            if due:
                self._changed, self._announced = False, now
            return due

    def snapshot(self, name_for: Callable[[str], str | None] = lambda _key: None) -> list[dict]:
        with self._lock:
            now = self._clock()
            self._prune(now)
            rows = sorted(self._rows.items(), key=lambda item: item[1][0])
        return [{"id": number, "receiver": _label(name_for(key) or label, key), **facts,
                 "observed_age_ms": int((now - seen) * 1000)}
                for key, (number, seen, label, facts) in rows]
