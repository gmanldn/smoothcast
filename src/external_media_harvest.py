"""Coalesce passive receiver facts before private background persistence."""
from __future__ import annotations

from collections import OrderedDict
import json
import math
import re
import threading
import time

import media_knowledge
import playback_state

MAX_PENDING = 32
MAX_RECENT = 256

# Explicit receiver labels only; no domain guessing, URL parsing or app/session IDs.
_PROVIDERS = {
    "netflix": "netflix", "prime video": "prime-video", "amazon prime video": "prime-video",
    "disney+": "disney-plus", "disney plus": "disney-plus", "apple tv": "apple-tv",
    "apple tv+": "apple-tv", "paramount+": "paramount-plus", "paramount plus": "paramount-plus",
    "bbc iplayer": "bbc-iplayer", "itvx": "itvx", "channel 4": "channel-4",
    "now": "now", "now tv": "now", "max": "max", "hbo max": "max",
    "hulu": "hulu", "peacock": "peacock", "youtube": "youtube", "spotify": "spotify",
}


def _reported_provider(info):
    label = info.get("display_name")
    return _PROVIDERS.get(label.strip().casefold()) if isinstance(label, str) and len(label) <= 80 else None


def _quantity(value, maximum):
    if type(value) in (int, float) and 0 < value <= maximum and math.isfinite(value):
        return value
    return None


def evidence(info):
    """No source URL, receiver ID, position, custom data or invented byte hash."""
    if not isinstance(info, dict):
        return None
    query = playback_state.external_title_query(info)
    if playback_state.external_is_mirroring(info):
        return None  # mirror transport duration/size are not source media evidence
    key = media_knowledge.identity_key(playback_state.external_video_identity(info), query)
    if key is None and query and query[0] == "programme":
        # Bare title only: observations, never a trusted runtime cache key.
        key = json.dumps(query, ensure_ascii=True)
    provider = _reported_provider(info)
    # Anonymous provider observations deliberately have no programme runtime or
    # byte evidence: several unrelated titles can share the same receiver app.
    provider_only = key is None
    if provider_only:
        if provider is None:
            return None
        key = "provider:" + provider
    facts = {"reported_provider": provider} if provider else {}
    metadata = info.get("media_metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    for field, maximum in (("duration", 7 * 86400), ("size_bytes", 2**53 - 1),
                           ("bitrate_bps", 10**10), ("width", 32768), ("height", 32768),
                           ("frame_rate", 1000), ("sample_rate_hz", 10**6), ("audio_channels", 256)):
        value = _quantity(info.get(field), maximum)
        if value is None and field != "duration":
            value = _quantity(metadata.get(field), maximum)
        if value is not None:
            facts[field] = value
    for field in ("video_codec", "audio_codec"):
        value = info.get(field, metadata.get(field))
        if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}", value):
            facts[field] = value
    mime = info.get("content_type")
    if isinstance(mime, str) and re.fullmatch(r"[a-zA-Z0-9.+-]{1,40}/[a-zA-Z0-9.+-]{1,60}", mime):
        facts["content_type"] = mime.lower()
    stream = info.get("stream_type")
    if stream in ("LIVE", "BUFFERED", "NONE"):
        facts["stream_type"] = stream
    if provider_only:
        facts = {field: value for field, value in facts.items()
                 if field in ("reported_provider", "content_type", "stream_type")}
    if not facts:
        return None
    return key, json.dumps(facts, sort_keys=True, separators=(",", ":"))


class ExternalHarvester:
    """One admitted worker, bounded queue and recent-result deduplication."""

    def __init__(self, store, submit):
        self.store, self.submit = store, submit
        self._lock = threading.Lock()
        self._pending = OrderedDict()
        self._recent = OrderedDict()
        self._active = None

    def observe(self, info):
        record = evidence(info)
        if record is None:
            return
        with self._lock:
            if record in self._recent and time.monotonic() - self._recent[record] < 86400:
                self._recent.move_to_end(record)
            else:
                self._pending[record] = None
                while len(self._pending) > MAX_PENDING:
                    self._pending.popitem(last=False)
            if self._active is not None or not self._pending:
                return
            token = object()
            self._active = token
        try:
            accepted = self.submit(lambda: self._drain(token), done=lambda: self._release(token))
        except Exception:  # noqa: BLE001 - optional persistence must never interrupt playback
            accepted = False
        if accepted is False:
            self._release(token)

    def _release(self, token):
        with self._lock:
            if self._active is token:
                self._active = None

    def _drain(self, token):
        # Drain a bounded backlog; each admission remains finite even during
        # rapid source changes. Repeat samples cannot amplify DB writes.
        try:
            for _ in range(MAX_PENDING):
                with self._lock:
                    if self._active is not token or not self._pending:
                        break
                    record, _ = self._pending.popitem(last=False)
                    if record in self._recent and time.monotonic() - self._recent[record] < 86400:
                        continue
                if not self.store.record_observation(*record):
                    # Retry on a subsequent observation, not a busy loop.
                    with self._lock:
                        self._pending[record] = None
                        while len(self._pending) > MAX_PENDING:
                            self._pending.popitem(last=False)
                    break
                with self._lock:
                    self._recent[record] = time.monotonic()
                    self._pending.pop(record, None)
                    while len(self._recent) > MAX_RECENT:
                        self._recent.popitem(last=False)
        finally:
            self._release(token)
