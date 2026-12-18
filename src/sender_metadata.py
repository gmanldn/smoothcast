"""Read-only sender metadata lease; no network, disk or playback authority.

The caller must authenticate and obtain explicit sender consent before binding.
A lease is scoped to one *observed* mirror session, never a guessed tab or TV.
All methods are called under the owner's existing observation lock.
"""
from __future__ import annotations

import hashlib
import secrets

REPORT_TTL = 10.0
LEVEL_TTL = 3.0
BIND_TTL = 30.0
from sender_report import MAX_SECONDS, report as _report  # noqa: F401 - re-exported lease constants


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
        if "levels" in sample:
            if now - self._received >= LEVEL_TTL:
                sample.pop("levels")
            else:
                sample["levels"] = dict(sample["levels"])
        position = sample["position"]
        if position is not None and not sample["paused"]:
            position += max(0.0, now - self._received) * sample["rate"]
        if position is not None:
            sample["position"] = round(min(position, sample["duration"] or MAX_SECONDS), 3)
        return sample
