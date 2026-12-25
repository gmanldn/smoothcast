"""In-memory "players nearby" presence and room invitations for SuperQuiz (#9442; ported from actifix superquiz 1.3.6, GPL-3.0-or-later).

A browser on the local network announces a display name with a heartbeat. Other
browsers can list who is nearby (opaque public id + name only) and a host can
invite one of them to an open room. The invitee learns about it on their next
heartbeat. Nothing is persisted; entries expire quickly and the store is bounded.
"""
from __future__ import annotations

import secrets
import threading
import time
from typing import Any

PRESENCE_TTL_SECONDS = 30.0
INVITE_TTL_SECONDS = 120.0
MAX_PRESENCE = 100
MAX_PRESENCE_PER_OWNER = 8   # one device's next entry replaces its own oldest
MAX_INVITES_PER_PLAYER = 5


def clean_name(value: object) -> str:
    return " ".join(str(value or "").split())[:32]


class PresenceStore:
    def __init__(self, *, clock=time.monotonic, token_factory=None) -> None:
        self._clock = clock
        self._token = token_factory or (lambda size=16: secrets.token_urlsafe(size))
        self._lock = threading.RLock()
        # secret -> {"id", "name", "seen", "invites": [{"code","host_name","at"}]}
        self._entries: dict[str, dict[str, Any]] = {}

    def _prune_locked(self) -> None:
        now = self._clock()
        self._entries = {s: e for s, e in self._entries.items() if now - e["seen"] <= PRESENCE_TTL_SECONDS}
        for entry in self._entries.values():
            entry["invites"] = [i for i in entry["invites"] if now - i["at"] <= INVITE_TTL_SECONDS]

    def heartbeat(self, secret: str, name: object, dismiss: object = None,
                  *, owner: str = "") -> dict[str, Any]:
        """Register or refresh a player; return their public id and pending invites.

        ``secret`` is empty on the first call: a new one is issued (and returned
        only then). ``dismiss`` lists room codes whose invitation should be dropped.
        """
        clean = clean_name(name)
        if not clean:
            raise ValueError("Enter a name to appear to nearby players")
        with self._lock:
            self._prune_locked()
            created = False
            entry = self._entries.get(secret) if secret else None
            if entry is None:
                if owner:
                    mine = sorted((s for s, e in self._entries.items() if e["owner"] == owner),
                                  key=lambda s: self._entries[s]["seen"])
                    for old in mine[:max(0, len(mine) - MAX_PRESENCE_PER_OWNER + 1)]:
                        del self._entries[old]
                if len(self._entries) >= MAX_PRESENCE:
                    raise ValueError("Too many players are online right now")
                secret = self._token(16)
                entry = {"id": self._token(6), "name": clean, "seen": 0.0, "invites": [], "owner": owner}
                self._entries[secret] = entry
                created = True
            entry["name"] = clean
            entry["seen"] = self._clock()
            if isinstance(dismiss, list):
                drop = {str(code).upper() for code in dismiss[:10]}
                entry["invites"] = [i for i in entry["invites"] if i["code"] not in drop]
            result = {"id": entry["id"], "invites": [
                {"code": i["code"], "host_name": i["host_name"]} for i in entry["invites"]]}
            if created:
                result["secret"] = secret
            return result

    def leave(self, secret: str) -> None:
        with self._lock:
            self._entries.pop(secret, None)

    def nearby(self) -> list[dict[str, str]]:
        """Fresh players, oldest first. Public id and name only; never the secret."""
        with self._lock:
            self._prune_locked()
            return [{"id": e["id"], "name": e["name"]}
                    for e in sorted(self._entries.values(), key=lambda e: e["seen"])]

    def invite(self, target_id: str, code: str, host_name: str) -> bool:
        """Queue an invitation for a nearby player. Returns False if they are gone."""
        with self._lock:
            self._prune_locked()
            entry = next((e for e in self._entries.values() if e["id"] == target_id), None)
            if entry is None:
                return False
            entry["invites"] = [i for i in entry["invites"] if i["code"] != code]
            entry["invites"].append({"code": code, "host_name": clean_name(host_name) or "Host", "at": self._clock()})
            del entry["invites"][:-MAX_INVITES_PER_PLAYER]
            return True
