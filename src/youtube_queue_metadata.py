"""Bounded queue-only YouTube enrichment; no playback or acquisition authority."""
from __future__ import annotations

from collections import OrderedDict
import math
import secrets
import threading
import time

import native_youtube
import portal_cover
import youtube_captions
from queue_metadata import portal_queue_id

LIMIT = 64
RETRY = 60.0
TTL = 3600.0


def clean(video, raw):
    """An exact ID is mandatory; never project arbitrary provider payloads or URLs."""
    if not isinstance(raw, dict) or raw.get("id") != video:
        return {}
    result = {}
    for key, maximum in (("title", 200), ("channel", 100)):
        value = raw.get(key)
        if isinstance(value, str):
            value = "".join(c for c in value[:maximum] if c.isprintable()).strip()
            if value:
                result[key] = value
    duration = raw.get("duration")
    if type(duration) in (int, float) and 0 < duration <= 7 * 86400 and math.isfinite(duration):
        result["duration"] = float(duration)
    return result


class QueueYouTubeMetadata:
    """Single-flight worker; hot rows and image reads never touch network or disk.

    Search seeds are trusted server results, not arbitrary browser metadata.
    Retiring the item or revoking lookup consent fences in-flight publication.
    """
    def __init__(self, submit, provider, enabled, changed, *, clock=time.monotonic):
        self.submit, self.provider, self.enabled, self.changed = submit, provider, enabled, changed
        self.clock = clock
        self.lock = threading.RLock()
        self.current = {}
        self.rows = OrderedDict()
        self.pending = None
        self.epoch = 0

    def seed(self, results):
        if not self.enabled():
            return
        with self.lock:
            for raw in results[:10] if isinstance(results, list) else ():
                video = raw.get("id") if isinstance(raw, dict) else None
                if not isinstance(video, str) or not native_youtube.VIDEO.fullmatch(video):
                    continue
                facts = clean(video, raw)
                if facts:
                    row = self.rows.setdefault(video, {})
                    row["facts"] = {**facts, **row.get("facts", {})}
                    if row["facts"] == facts and {"title", "channel", "duration"} <= facts.keys():
                        row["seeded_until"] = self.clock() + TTL
                    self.rows.move_to_end(video)
            self._trim()

    def _trim(self):
        while len(self.rows) > LIMIT:
            victim = next((v for v in self.rows if v not in self.current.values()), None)
            if victim is None:
                victim = next(iter(self.rows))
            self.rows.pop(victim)

    def sync(self, items):
        """Admit one job in queue order, with negative-cache backoff."""
        allowed = self.enabled()
        wanted = {portal_queue_id(item): video for item in items
                  if (video := native_youtube.video_id(item)) is not None}
        wanted = dict(list(wanted.items())[:LIMIT]) if allowed else {}
        with self.lock:
            if not allowed:
                self.epoch += 1
                self.rows.clear()
            self.current = wanted
            if self.pending is not None or not wanted:
                return
            provider = self.provider()
            if provider is None:
                return
            now = self.clock()
            video = next((v for v in wanted.values()
                          if self.rows.get(v, {}).get("retry", 0) <= now), None)
            if video is None:
                return
            marker = (video, self.epoch, object())
            self.pending = marker
            row = self.rows.setdefault(video, {})
            row["retry"] = now + RETRY
            self.rows.move_to_end(video)
            self._trim()
        try:
            self.submit(lambda: self._work(marker, provider))
        except RuntimeError:
            with self.lock:
                if self.pending == marker:
                    self.pending = None

    def _seed_is_fresh(self, video):
        with self.lock:
            return self.rows.get(video, {}).get("seeded_until", 0) > self.clock()

    def _publish_facts(self, video, facts, cancelled):
        """Expose verified text without waiting for optional image I/O."""
        if not facts:
            return
        with self.lock:
            if cancelled():
                return
            row = self.rows.setdefault(video, {})
            previous = row.get("facts", {})
            merged = {**previous, **facts}
            if merged == previous:
                return
            row["facts"] = merged
        self.changed()

    def _work(self, marker, provider):
        video, epoch, _token = marker

        def cancelled():
            with self.lock:
                return (not self.enabled() or epoch != self.epoch
                        or video not in self.current.values() or self.pending != marker)

        facts, art, failed = {}, None, False
        try:
            # A Find seed carries no caption tracks, so it still needs the exact-video lookup.
            if not cancelled() and not (self._seed_is_fresh(video) and youtube_captions.known(video)):
                resolver = getattr(provider, "youtube_metadata", None)
                if callable(resolver):
                    try:
                        facts = clean(video, resolver(video, cancelled))
                    except Exception:  # noqa: BLE001 - optional display lookup never prevents artwork
                        facts, failed = {}, True
                self._publish_facts(video, facts, cancelled)
            if not cancelled():
                with self.lock:
                    existing = self.rows.get(video, {}).get("art")
                art = existing or portal_cover.fetch_external(
                    portal_cover.ExternalCover(
                        f"https://i.ytimg.com/vi/{video}/hqdefault.jpg",
                        "YouTube video", None, ""), provider, cancelled)
        except Exception:  # noqa: BLE001 - an external failure is a retryable metadata miss
            art = None
        finally:
            published = False
            with self.lock:
                if not cancelled():
                    row = self.rows.setdefault(video, {})
                    if art is not None and row.get("art") != art:
                        row["art"], row["thumbnail"] = art, secrets.token_hex(8)
                    row["retry"] = self.clock() + (TTL if not failed and row.get("facts", {}).get("duration")
                                                    and row.get("art") else RETRY)
                    self.rows.move_to_end(video)
                    self._trim()
                    published = True
                if self.pending == marker:
                    self.pending = None
            if published or self.enabled():
                self.changed()

    def view(self, item):
        video = native_youtube.video_id(item)
        if video is None or not self.enabled():
            return {}
        with self.lock:
            row = self.rows.get(video, {})
            result = dict(row.get("facts", {}))
            if row.get("thumbnail"):
                result["thumbnail"] = row["thumbnail"]
            return result

    def image(self, queue_id, token):
        if not self.enabled():
            return None
        with self.lock:
            video = self.current.get(queue_id)
            row = self.rows.get(video, {})
            return row.get("art") if token and row.get("thumbnail") == token else None
