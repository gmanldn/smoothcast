"""Read-only external duration lookup; exact public IDs and explicit owner opt-in.

The observation epoch is independent of the receiver control/ownership fence.
A late provider completion can only supply a duration for the current observed
identity. Provider I/O runs in the caller's existing bounded background worker.
"""
from __future__ import annotations

import math
import re

from external_duration import DurationResolver
from playback_state import (ExternalDuration, external_display_duration, external_title_identity,
                            external_title_query, external_video_identity)


def _norm(value: object) -> str:
    return " ".join(re.sub(r"[\W_]+", " ", str(value or "")).casefold().split())


def library_duration_from_rows(query: tuple, rows: list) -> float | None:
    """Exact local-library runtime for a film/episode identity, else None.

    Ambiguity (several rows with different runtimes) and implausible values
    are rejected rather than guessed. Pure; the caller supplies bounded rows.
    """
    if not (isinstance(query, tuple) and len(query) == 4 and isinstance(rows, list)):
        return None
    kind, name, a, b = query
    found: set[float] = set()
    for row in rows[:200]:
        if not isinstance(row, dict) or row.get("kind") != "video":
            continue
        if kind == "episode":
            ok = (_norm(row.get("show")) == _norm(name) and row.get("season") == a
                  and row.get("episode") == b)
        else:
            ok = _norm(row.get("title")) == _norm(name) and row.get("year") == a
        value = row.get("duration")
        if (ok and type(value) in (int, float) and math.isfinite(value)
                and 0 < value <= 24 * 3600):
            found.add(float(value))
    return found.pop() if len(found) == 1 else None


class Observation:
    def __init__(self, provider, start):
        self.provider = provider
        self._key = None
        self.generation = 0
        self._resolver = DurationResolver(self._lookup, start, generation_aware=True,
                                          max_inflight=1)

    def _lookup(self, identity, generation):
        if generation != self.generation:
            return None
        key = self._key
        if key is None:
            return None
        _receiver, _identity, _session, query, youtube_id, network = key
        cancelled = lambda: generation != self.generation  # noqa: E731
        seconds = None
        if youtube_id and callable(getattr(self.provider, "youtube_duration", None)):
            try:
                seconds = self.provider.youtube_duration(youtube_id, cancelled)
            except (OSError, ValueError, TimeoutError):
                pass  # provider failure must not prevent the next qualified stage
        local = getattr(self.provider, "library_duration", None)
        if seconds is None and query and callable(local) and not cancelled():
            try:
                seconds = local(query, cancelled)  # local library: no third party, no consent
            except (OSError, ValueError, TimeoutError):
                pass
        if seconds is None and query and network and not cancelled():
            lookup = getattr(self.provider, "title_duration", None)
            if callable(lookup):
                seconds = lookup(query, cancelled)
        if seconds is None or cancelled():
            return None
        return ExternalDuration(identity, generation, seconds)

    def reset(self):
        if self._key is not None:
            self._key = None
            self.generation += 1

    def observe(self, info, receiver, *, enabled, title_enabled=False, request=True):
        youtube_id = external_video_identity(info) if enabled else None
        local = callable(getattr(self.provider, "library_duration", None))
        query = external_title_query(info) if (title_enabled or local) else None
        identity = youtube_id or (external_title_identity(info) if query else None)
        media_session = info.get("media_session_id") if isinstance(info, dict) else None
        key = (receiver, identity, media_session, query, youtube_id, bool(title_enabled)) if identity else None
        if key != self._key:
            self._key = key
            self.generation += 1
        if key is None or external_display_duration(info)[1] in {"live", "receiver"}:
            return None, self.generation
        if request:
            self._resolver.request(identity, self.generation)
        return self._resolver.get(identity, self.generation), self.generation


LOOKUP_KEY = "external_duration_lookup"
TITLE_LOOKUP_KEY = "external_title_duration_lookup"


def label(info, total, provenance):
    from playback_state import external_length_label

    if provenance == "live":
        return "Live"
    if total <= 0:
        return "Length unknown"
    text = external_length_label({"duration": total})
    return f"{text} (estimated)" if provenance in {"provider", "estimate"} else text


def reset_window(window):
    observer = getattr(window, "_external_duration_observation", None)
    if observer is not None:
        observer.reset()
    window._external_duration_label = None


def observe_window(window, info, *, submit):
    """Called on the control owner only; never contact a provider synchronously."""
    cfg = getattr(window, "cfg", {})
    enabled = cfg.get(LOOKUP_KEY) is True
    title_enabled = cfg.get(TITLE_LOOKUP_KEY) is True
    current = getattr(window, "_portal", None)
    provider = getattr(getattr(current, "server", None), "link_readiness_provider", None)
    observer = getattr(window, "_external_duration_observation", None)
    if not ((enabled and callable(getattr(provider, "youtube_duration", None)))
            or (title_enabled and callable(getattr(provider, "title_duration", None)))):
        reset_window(window)
        return None, None
    if observer is None or observer.provider is not provider:
        def start(work):
            return submit(work, done=lambda _value: refresh_window(window),
                          domain="background")
        observer = window._external_duration_observation = Observation(provider, start)
    return observer.observe(info, window._device(), enabled=enabled, title_enabled=title_enabled)


def refresh_window(window):
    """Apply a completed result without resetting the elapsed-time anchor."""
    if getattr(window, "_closing", False) or not getattr(window, "external", False):
        return
    observer = getattr(window, "_external_duration_observation", None)
    clock = getattr(window, "_external_display_clock", None)
    current = getattr(window, "_portal", None)
    provider = getattr(getattr(current, "server", None), "link_readiness_provider", None)
    if observer is None or clock is None or observer.provider is not provider:
        return
    info = window.device_info
    enabled = window.cfg.get(LOOKUP_KEY) is True
    metadata, generation = observer.observe(
        info, window._device(), enabled=enabled,
        title_enabled=window.cfg.get(TITLE_LOOKUP_KEY) is True, request=False)
    total, provenance = external_display_duration(info, metadata, generation=generation)
    position = clock.value()
    if provenance in {"provider", "estimate"} and position is not None and position > total:
        return  # stale provider length cannot move the observed playhead backwards
    clock.duration = total
    window._external_duration_label = label(info, total, provenance)
    from playback_state import external_details

    if hasattr(window, "np_meta"):
        window.np_meta.set_text(external_details(info, length_label=window._external_duration_label))
    publish = getattr(window, "_publish_portal_status", None)
    if callable(publish):
        publish()
