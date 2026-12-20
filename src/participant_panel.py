"""Host-side participant panel model and room policy store (#322). Pure + atomic file IO.

``rows`` turns raw participant records into display rows (friendly name, role,
activity age, connection). ``Policy`` holds only non-secret room settings
(default guest role, lock) and saves them atomically; session tokens are never
stored, so restart keeps policy but drops old guest sessions.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

ROLES = ("viewer", "controller", "host")
ONLINE_S = 30.0
MAX_POLICY_BYTES = 4096      # a real policy file is ~50 bytes; anything bigger is hostile or corrupt


def age_label(seconds: float) -> str:
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds):
        return "never"
    s = max(0, int(seconds))
    if s < 10:
        return "just now"
    if s < 60:
        return f"{s}s ago"
    if s < 3600:
        return f"{s // 60} min ago"
    return f"{s // 3600} h ago"


def rows(participants: list[dict], now: float) -> list[dict]:
    out = []
    if not isinstance(participants, (list, tuple)):
        return []
    for p in participants:
        if not isinstance(p, dict):
            continue                         # malformed persisted entry: drop, never crash the panel
        seen = p.get("last_seen")
        age = None
        if isinstance(seen, (int, float)) and not isinstance(seen, bool):
            try:
                a = now - seen
                if math.isfinite(a) and a >= -ONLINE_S:   # NaN/inf/far-future => never seen
                    age = float(a)
            except (TypeError, OverflowError, ValueError):
                pass
        role = p.get("role") if p.get("role") in ROLES else "viewer"
        out.append({
            "id": str(p.get("id", "")),
            "name": (str(p.get("name") or "").strip() or "Guest")[:40],
            "role": role,
            "activity": age_label(age) if age is not None else "never",
            "online": age is not None and age <= ONLINE_S,
            "can_change": role != "host",       # the host row is never demotable/revocable
        })
    out.sort(key=lambda r: (not r["online"], r["name"].lower()))
    return out


def empty_message(participants: list[dict]) -> str:
    return "" if participants else "Nobody has joined yet. Share the room link or PIN from the front page."


class Policy:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.default_role = "viewer"
        self.locked = False
        try:
            with open(self.path, "rb") as fh:
                raw = fh.read(MAX_POLICY_BYTES + 1)
        except FileNotFoundError:
            return                           # first run: documented defaults
        except OSError:
            self.locked = True               # present but unreadable: fail closed
            return
        try:
            if len(raw) > MAX_POLICY_BYTES:
                raise ValueError("policy file too large")
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("policy is not an object")
            role = data.get("default_role")
            if isinstance(role, str) and role in ROLES[:2]:
                self.default_role = role
            # only an explicit boolean false opens the room; anything else stays locked
            self.locked = data.get("locked") is not False
        except (ValueError, RecursionError, MemoryError):    # incl. UnicodeDecodeError, deep nesting
            self.default_role, self.locked = "viewer", True   # corrupt state must not widen access

    def set_default_role(self, role: str) -> bool:
        if not isinstance(role, str) or role not in ROLES[:2]:   # a new guest can never default to host
            return False
        old, self.default_role = self.default_role, role
        try:
            self._save()
        except OSError:
            self.default_role = old          # do not keep an unpersisted widening in memory
            raise
        return True

    def set_locked(self, locked: bool) -> None:
        self.locked = bool(locked)
        self._save()

    def role_for_new_guest(self) -> str | None:
        return None if self.locked else self.default_role

    def _save(self) -> None:
        import store  # atomic, fsynced, owner-only (#701)
        if not store.Store(self.path).write({"default_role": self.default_role, "locked": self.locked}):
            raise OSError(f"could not save {self.path}")


class GuestRefused(Exception):
    """A new guest was refused by room policy; nothing was registered."""
    status = 403
    code = "room.locked"
    message = "This room is not accepting new guests right now. Ask the host to unlock it."


def admit_guest(policy: "Policy", register):
    """The only supported way to turn ``role_for_new_guest()`` into a join (#2818).

    A ``None`` role means the room is locked (or its policy file was corrupt and
    failed closed). Refuse with ``GuestRefused`` *before* calling ``register``,
    so no participant, session or event is created for a refused guest. On
    success ``register(role)`` is called exactly once with a valid guest role.
    """
    role = policy.role_for_new_guest() if policy is not None else None
    if role not in ROLES[:2]:                # None or anything unexpected: never widen access
        raise GuestRefused(GuestRefused.message)
    return register(role)
