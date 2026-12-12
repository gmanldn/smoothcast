"""Opt-in 'who's home' presence (#432). Pure + atomic JSON; clock injected.

A resident's phone pings ``/api/presence`` (PWA, <= every 10 min). Only ``last_seen`` is kept; there is no
history. Opting out erases it. Home = opted in and seen within ``HOME_TTL_S``. Visible to residents only.
Honest limit: a phone in a pocket with the browser closed may read as away. No scanning, Bluetooth or GPS.
"""
from __future__ import annotations

import json
import math
import re
import store
from pathlib import Path

SETTING = "Count me as home when my phone is on the Wi-Fi"
MIN_PING_S, HOME_TTL_S, MAX_RESIDENTS = 600.0, 1500.0, 50
MAX_FILE_BYTES = 64 * 1024
_RID = re.compile(r"[A-Za-z0-9_\-]{1,40}\Z")


class Presence:
    def __init__(self, path: Path | None = None, clock=None) -> None:
        import time
        self.path, self.clock = (Path(path) if path else None), clock or time.time
        self.d: dict[str, dict] = {}                      # rid -> {opt_in, last_seen}
        if self.path:
            self._load()

    def _load(self) -> None:
        """Load defensively: a bad file is ignored, never fatal and never unbounded."""
        if self.path is None:
            return
        try:
            with self.path.open("rb") as fh:
                payload = fh.read(MAX_FILE_BYTES + 1)
            if len(payload) > MAX_FILE_BYTES:
                return
            residents = json.loads(payload).get("residents")
            if not isinstance(residents, dict):
                return
            for k, v in residents.items():
                if len(self.d) >= MAX_RESIDENTS:
                    break
                if isinstance(k, str) and _RID.match(k) and isinstance(v, dict):
                    self.d[k] = {"opt_in": v.get("opt_in") is True, "last_seen": self._seen(v.get("last_seen"))}
        except (OSError, ValueError, AttributeError, TypeError, RecursionError):
            return

    def _seen(self, value):
        """A usable sighting time: finite, non-negative, not in the future (else None)."""
        if type(value) is bool or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            return None
        return float(value) if value <= self.clock() else None

    def set_opt_in(self, rid: str, on: bool) -> bool:
        if not isinstance(rid, str) or not _RID.match(rid) or (rid not in self.d and len(self.d) >= MAX_RESIDENTS):
            return False
        self.d[rid] = {"opt_in": bool(on), "last_seen": None}      # toggling either way drops any old sighting
        self._save()
        return True

    def ping(self, rid: str) -> dict:
        e = self.d.get(rid) if isinstance(rid, str) else None
        if not e or not e["opt_in"]:
            return {"ok": False, "error": "Presence is off for this person."}
        now = self.clock()
        if e["last_seen"] is not None and 0 <= now - e["last_seen"] < MIN_PING_S / 2:
            return {"ok": True, "throttled": True}
        e["last_seen"] = now
        self._save()
        return {"ok": True, "next_ping_s": MIN_PING_S}

    def home(self, rid: str) -> bool:
        e = self.d.get(rid) if isinstance(rid, str) else None
        return bool(e and e["opt_in"] and e["last_seen"] is not None and 0 <= self.clock() - e["last_seen"] < HOME_TTL_S)

    def listing(self, viewer_rid: str | None, residents: list[str]) -> list[dict] | None:
        """GET /api/presence -> [{resident_id, home}] for opted-in residents; None (403) for non-residents."""
        if viewer_rid is None or viewer_rid not in residents:
            return None
        return [{"resident_id": r, "home": self.home(r)} for r in residents if self.d.get(r, {}).get("opt_in")]

    def at_home(self, residents: list[str]) -> list[str]:
        """Small interface for suggestions / the movie picker (#392)."""
        return [r for r in residents if self.home(r)]

    def forget(self, rid: str) -> None:
        if self.d.pop(rid, None) is not None:
            self._save()

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        store.replace_bytes(self.path, json.dumps({"version": 1, "residents": self.d}).encode("utf-8"))
