"""Read-only sender metadata lease; no network, disk or playback authority.

The caller must authenticate and obtain explicit sender consent before binding.
A lease is scoped to one *observed* mirror session, never a guessed tab or TV.
All methods are called under the owner's existing observation lock.
"""
from __future__ import annotations

import hashlib
import math
import re
import secrets

REPORT_TTL = 10.0
BIND_TTL = 30.0
MAX_SECONDS = 7 * 86400
_FIELDS = frozenset({"title", "duration", "position", "paused", "rate"})
_GENERIC = frozenset({"chrome", "chrome mirroring", "chrome tab casting",
                      "casting tab", "tab casting", "title unavailable"})


def mirror_key(receiver, info):
    if (not isinstance(info, dict) or not isinstance(receiver, str) or not receiver
            or str(info.get("display_name") or "").strip().casefold() != "chrome mirroring"):
        return None
    app, session = info.get("app_id"), info.get("media_session_id")
    cast_session = info.get("receiver_session_id")
    session = session if type(session) is int and session > 0 else None
    cast_session = cast_session if isinstance(cast_session, str) and 0 < len(cast_session) <= 128 else None
    if not isinstance(app, str) or not app or (session is None and cast_session is None):
        return None
    content = info.get("content_id")
    return receiver, app, cast_session, session, content if isinstance(content, str) else None


def fingerprint(key):
    """Opaque name for one observed mirror session; lets a consented sender renew
    an expired lease for that same session and never for a different one."""
    return None if key is None else hashlib.sha256(repr(key).encode()).hexdigest()[:32]


def _number(value, low, high):
    return (float(value) if type(value) in (int, float)
            and low <= value <= high and math.isfinite(value) else None)


def _report(payload):
    if not isinstance(payload, dict) or set(payload) != _FIELDS:
        return None
    title = payload["title"]
    if title is not None:
        if (not isinstance(title, str) or not 1 <= len(title.strip()) <= 200
                or title.strip().casefold() in _GENERIC
                or any(not ch.isprintable() or ch in "/\\@" for ch in title)
                or re.search(r":(?!\s)", title)
                or re.fullmatch(r"[0-9a-fA-F]{24,}", title.strip())):
            return None
        title = title.strip()
    duration = _number(payload["duration"], 0.001, MAX_SECONDS)
    position = _number(payload["position"], 0, MAX_SECONDS)
    rate = _number(payload["rate"], 0.05, 4)
    if (payload["duration"] is not None and duration is None
            or payload["position"] is not None and position is None
            or duration is not None and position is not None and position > duration
            or type(payload["paused"]) is not bool or rate is None
            or title is None and duration is None and position is None):
        return None
    return dict(title=title, duration=duration, position=position,
                paused=payload["paused"], rate=rate)


class SenderMetadataBridge:
    def __init__(self, clock):
        self.clock = clock
        self.revoke()

    def revoke(self):
        changed = self._sample is not None if hasattr(self, "_sample") else False
        self._key = self._token = self._sample = None
        self._sequence = -1
        self._expires = self._received = 0.0
        return changed

    def bind(self, key):
        """Only the already-consented caller may mint a fresh one-session grant."""
        self.revoke()
        if key is None:
            return None
        self._key, self._token = key, secrets.token_urlsafe(32)
        self._expires = self.clock() + BIND_TTL
        return self._token

    def owns(self, token):
        return (self._token is not None and isinstance(token, str) and token.isascii()
                and len(token) == len(self._token) and secrets.compare_digest(token, self._token))

    def reconcile(self, key):
        if self._key is not None and (key != self._key or self.clock() >= self._expires):
            return self.revoke()
        return False

    def accept(self, token, key, sequence, payload):
        if (key != self._key or self.clock() >= self._expires
                or self._token is None or not isinstance(token, str)
                or not token.isascii() or len(token) != len(self._token)
                or not secrets.compare_digest(token, self._token)
                or type(sequence) is not int or not self._sequence < sequence <= 2**63 - 1):
            return False
        sample = _report(payload)
        if sample is None:
            return False
        self._sample, self._sequence = sample, sequence
        self._received = self.clock()
        self._expires = self._received + REPORT_TTL
        return True

    def view(self, key):
        now = self.clock()
        if key != self._key or self._sample is None or now >= self._expires:
            return None
        sample = dict(self._sample)
        position = sample["position"]
        if position is not None and not sample["paused"]:
            position += max(0.0, now - self._received) * sample["rate"]
        if position is not None:
            sample["position"] = round(min(position, sample["duration"] or MAX_SECONDS), 3)
        return sample
