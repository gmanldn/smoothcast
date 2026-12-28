"""Request board (#391): ask the house for a film or album that isn't in the library. Pure + atomic JSON.

Max 100 open requests; guest requests expire after 14 days; duplicates (normalised text) become +1;
requester or host may delete; fulfilling notifies the requester (kept for a returning guest identity).
No download or acquisition integration by design.
"""
from __future__ import annotations

import re
import secrets
import unicodedata
from pathlib import Path

import store

MAX_OPEN, MAX_TEXT, GUEST_TTL_S, NOTE_TTL_S = 100, 80, 14 * 86400, 30 * 86400
EMPTY = "No requests yet. Ask for something you'd like to watch or hear."


def sanitise(text) -> str:
    s = unicodedata.normalize("NFKC", text if isinstance(text, str) else "")
    s = "".join(c for c in s if c.isprintable() or c == " ")
    return re.sub(r"\s+", " ", s).strip()[:MAX_TEXT].rstrip()


def norm(text: str) -> str:
    s = unicodedata.normalize("NFKD", sanitise(text).lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _stamp(value) -> bool:
    return type(value) in (int, float) and abs(value) < 1e15 and value == value


def _clean_reqs(raw) -> dict:
    """Keep each well-formed saved request; one bad row must not cost the others (or later crash)."""
    rows: dict = {}
    for rid, r in (raw.items() if isinstance(raw, dict) else ()):
        if (isinstance(rid, str) and isinstance(r, dict)
                and all(isinstance(r.get(k), str) for k in ("id", "text", "key", "kind", "owner", "status"))
                and isinstance(r.get("guest"), bool) and _stamp(r.get("created"))
                and isinstance(r.get("voters"), list) and all(isinstance(v, str) for v in r["voters"])):
            rows[rid] = r
    return rows


def _clean_notes(raw) -> list:
    return [n for n in (raw if isinstance(raw, list) else ())
            if isinstance(n, dict) and isinstance(n.get("to"), str)
            and isinstance(n.get("text"), str) and _stamp(n.get("at"))]


class Board:
    def __init__(self, path: Path | None = None, clock=None) -> None:
        import time
        self.path, self.clock = (Path(path) if path else None), clock or time.time
        self.reqs: dict[str, dict] = {}
        self.notes: list[dict] = []
        if self.path:
            try:
                d = store.Store(self.path).read()
                self.reqs, self.notes = _clean_reqs(d.get("reqs")), _clean_notes(d.get("notes"))
            except (OSError, ValueError, AttributeError, TypeError):
                pass

    def _expire(self) -> None:
        now = self.clock()
        for rid in [k for k, r in self.reqs.items() if r["guest"] and r["status"] == "open" and now - r["created"] > GUEST_TTL_S]:
            del self.reqs[rid]
        self.notes = [n for n in self.notes if now - n["at"] < NOTE_TTL_S]

    def add(self, text: str, who: str, guest: bool, kind: str = "film") -> dict:
        self._expire()
        clean, key = sanitise(text), norm(text)
        if not key:
            return {"ok": False, "message": "Type what you'd like to watch or hear."}
        for rid, r in self.reqs.items():
            if r["status"] == "open" and r["key"] == key:
                if who not in r["voters"]:
                    r["voters"].append(who)
                    self._save()
                return {"ok": True, "duplicate": True, "id": rid, "votes": len(r["voters"]), "message": f"Already requested — added your +1 to “{r['text']}”."}
        if sum(r["status"] == "open" for r in self.reqs.values()) >= MAX_OPEN:
            return {"ok": False, "message": "The request board is full for now."}
        rid = secrets.token_hex(6)
        self.reqs[rid] = {"id": rid, "text": clean, "key": key, "kind": kind if kind in ("film", "album", "show", "other") else "other",
                          "owner": who, "guest": bool(guest), "voters": [who], "created": self.clock(), "status": "open"}
        self._save()
        return {"ok": True, "duplicate": False, "id": rid, "votes": 1}

    def delete(self, rid: str, who: str, host: bool) -> bool:
        r = self.reqs.get(rid)
        if not r or not (host or r["owner"] == who):
            return False
        del self.reqs[rid]
        self._save()
        return True

    def fulfil(self, rid: str, title: str, host: bool = True) -> bool:
        r = self.reqs.get(rid)
        if not r or r["status"] != "open" or not host:
            return False
        r["status"] = "done"
        for v in r["voters"]:
            self.notes.append({"to": v, "text": f"Your request '{r['text']}' is ready to watch.", "title": sanitise(title), "at": self.clock()})
        del self.reqs[rid]
        self._save()
        return True

    def notifications(self, who: str) -> list[str]:
        """Returned once; a returning guest with the same identity still gets theirs (until NOTE_TTL_S)."""
        self._expire()
        mine = [n for n in self.notes if n["to"] == who]
        if mine:
            self.notes = [n for n in self.notes if n["to"] != who]
            self._save()
        return [n["text"] for n in mine]

    def listing(self) -> dict:
        self._expire()
        rows = sorted((r for r in self.reqs.values() if r["status"] == "open"), key=lambda r: (-len(r["voters"]), r["created"]))
        return {"requests": [{"id": r["id"], "text": r["text"], "kind": r["kind"], "votes": len(r["voters"]), "guest": r["guest"]} for r in rows],
                "empty": EMPTY if not rows else ""}

    def _save(self) -> None:
        if not self.path:
            return
        # Store.write is atomic, owner-only and never raises on a full disk.
        store.Store(self.path).write({"reqs": self.reqs, "notes": self.notes})
