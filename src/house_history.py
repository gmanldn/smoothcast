"""House memory (#433): a shared 'what did we watch' log, separate from personal history. Pure + atomic JSON.

Append on playback start, finalise on stop; plays under 60 s watched are removed. Retention: 2 years or
20 000 events. Private-room events are visible to the room's owners only (stricter than control: even the
host does not see them here); guests get titles hidden. The host can clear everything. No analytics.
"""
from __future__ import annotations

import json
import math
import store
import time as _time
from pathlib import Path

MIN_WATCHED_S, MAX_EVENTS, MAX_AGE_S, PAGE = 60, 20_000, 2 * 365 * 86400, 50
HIDDEN_TITLE = "Something"
MAX_FILE_BYTES = 16 * 1024 * 1024        # a hostile or runaway file is refused, never slurped whole
MAX_SEQ = 2 ** 53
MAX_TS = 253402300799                    # 9999-12-31T23:59:59Z: later is not a renderable calendar day
MIN_SANE_CLOCK, MAX_SANE_CLOCK = 1_577_836_800, 4_102_444_800   # 2020-01-01 .. 2100-01-01 UTC
MAX_TZ_OFFSET_S = 14 * 3600             # the largest real UTC offset


def _num(value, *, low: float = 0.0):
    """A finite real number >= low, or None (bool, NaN and Infinity are not valid here)."""
    if type(value) not in (int, float) or not math.isfinite(value) or value < low:
        return None
    return value


def _clean_event(e) -> dict | None:
    """One persisted event reduced to the exact shape this module writes, or None to drop it."""
    if not isinstance(e, dict):
        return None
    seq, ts, watched = e.get("seq"), _num(e.get("ts")), _num(e.get("watched_seconds"))
    if type(seq) is not int or not 0 < seq <= MAX_SEQ or ts is None or ts > MAX_TS or watched is None:
        return None
    owners = e.get("private_to", [])
    resident = e.get("resident")
    text = [e.get(k, "") for k in ("room_id", "room", "content_key", "title")]
    # A malformed privacy list must fail closed (drop the event), never become 'visible to all'.
    if (not isinstance(owners, list) or len(owners) > 20 or not all(type(o) is str for o in owners)
            or not all(type(t) is str for t in text) or not (resident is None or type(resident) is str)):
        return None
    return {"seq": seq, "ts": ts, "room_id": text[0][:64], "room": text[1][:60], "private_to": owners,
            "content_key": text[2][:128], "title": text[3][:200],
            "resident": resident[:64] if resident else resident, "watched_seconds": int(watched)}


class History:
    def __init__(self, path: Path | None = None, clock=None) -> None:
        self.path, self.clock = (Path(path) if path else None), clock or _time.time
        self.events: list[dict] = []
        self.seq = 0
        if self.path:
            self._load()

    def _load(self) -> None:
        """Best-effort restore; any unreadable, oversized or hostile file starts an empty history."""
        if self.path is None:
            return
        try:
            with self.path.open("rb") as stream:
                raw = stream.read(MAX_FILE_BYTES + 1)
            if len(raw) > MAX_FILE_BYTES:
                return
            d = json.loads(raw.decode("utf-8"))
            rows = d["events"]
            if not isinstance(rows, list):
                return
            events = [c for c in map(_clean_event, rows[-MAX_EVENTS:]) if c is not None]
            top = d.get("seq", 0)
            self.events = events
            self.seq = max([e["seq"] for e in events] + [top if type(top) is int and 0 <= top <= MAX_SEQ else 0])
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError):
            self.events, self.seq = [], 0

    def start(self, room: dict, item: dict, resident: str | None = None) -> int:
        self.seq += 1
        self.events.append({"seq": self.seq, "ts": self._now(), "room_id": str(room.get("id", ""))[:64], "room": str(room.get("name", ""))[:60],
                            "private_to": list(room.get("private_to") or [])[:20], "content_key": str(item.get("content_key", ""))[:128],
                            "title": str(item.get("title", ""))[:200], "resident": resident, "watched_seconds": None})
        self._prune()
        self._save()
        return self.seq

    def stop(self, seq: int, watched_seconds: float) -> bool:
        for i, e in enumerate(self.events):
            if e["seq"] == seq:
                if not isinstance(watched_seconds, (int, float)) or watched_seconds < MIN_WATCHED_S:
                    del self.events[i]                   # very short plays are never recorded
                else:
                    e["watched_seconds"] = int(watched_seconds)
                self._save()
                return True
        return False

    def visible(self, e: dict, actor: str | None, role: str) -> bool:
        owners = e.get("private_to") or []
        return not owners or actor in owners

    def listing(self, actor: str | None, role: str, cursor: int | None = None, limit: int = PAGE, privacy: str = "full") -> dict:
        """GET /api/house-history?cursor= — newest first; cursor = last seq seen."""
        limit = max(1, min(int(limit), 200))
        rows = [e for e in reversed(self.events) if e["watched_seconds"] is not None and (cursor is None or e["seq"] < cursor) and self.visible(e, actor, role)]
        page, more = rows[:limit], len(rows) > limit
        hide = role == "guest" or privacy != "full"
        out = [{"seq": e["seq"], "ts": e["ts"], "room_id": e["room_id"], "room": e["room"], "title": HIDDEN_TITLE if hide else e["title"],
                "content_key": None if hide else e["content_key"], "watched_seconds": e["watched_seconds"], "resident": None if hide else e["resident"]} for e in page]
        return {"events": out, "next_cursor": page[-1]["seq"] if more and page else None}

    def clear(self, role: str) -> bool:
        if role != "host":
            return False
        self.events = []
        self._save()
        return True

    def _now(self) -> float:
        """The clock when plausible, else the newest recorded time (a bad clock must not poison the file)."""
        now = self.clock()
        if type(now) in (int, float) and MIN_SANE_CLOCK <= now <= MAX_SANE_CLOCK:
            return now
        return self.events[-1]["ts"] if self.events else float(MIN_SANE_CLOCK)

    def _prune(self) -> None:
        now = self.clock()
        if type(now) not in (int, float) or not MIN_SANE_CLOCK <= now <= MAX_SANE_CLOCK:
            return       # an unset, stepped or corrupt clock must never erase the house memory (NaN fails the range test)
        cutoff = now - MAX_AGE_S
        self.events = [e for e in self.events if e["ts"] >= cutoff][-MAX_EVENTS:]

    def _save(self) -> None:
        if not self.path:
            return
        store.Store(self.path).write({"version": 1, "seq": self.seq, "events": self.events})  # atomic, owner-only (#701)


def group_by_day_room(events: list[dict], tz_offset_s: int = 0) -> list[dict]:
    """History tab: [{day:'YYYY-MM-DD', rooms:[{room, events:[...]}]}], newest day first."""
    days: dict[str, dict[str, list]] = {}
    offset = _num(tz_offset_s, low=-MAX_TZ_OFFSET_S)
    offset = offset if offset is not None and offset <= MAX_TZ_OFFSET_S else 0
    for e in events:
        ts = _num(e.get("ts"))
        if ts is None or ts > MAX_TS - MAX_TZ_OFFSET_S:
            continue                                     # an unrenderable timestamp must not break the whole page
        day = _time.strftime("%Y-%m-%d", _time.gmtime(ts + offset))
        days.setdefault(day, {}).setdefault(e["room"], []).append(e)
    return [{"day": d, "rooms": [{"room": r, "events": v} for r, v in rooms.items()]} for d, rooms in sorted(days.items(), reverse=True)]
