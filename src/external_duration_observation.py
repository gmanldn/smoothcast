"""Read-only external duration lookup; exact public IDs and owner-configurable policy.

The observation epoch is independent of the receiver control/ownership fence.
A late provider completion can only supply a duration for the current observed
identity. Provider I/O runs in the caller's existing bounded background worker.
"""
from __future__ import annotations

import time

from config_defaults import DEFAULTS
from external_duration import DurationResolver
from playback_state import (MAX_EXTERNAL_RUNTIME, ExternalDuration, external_display_duration, external_title_identity,
                            external_title_query, external_video_identity)


def _valid_duration(seconds):
    """Reject invalid provider values so they cannot suppress a later fallback."""
    return type(seconds) in (int, float) and 0 < seconds <= MAX_EXTERNAL_RUNTIME


def _quiet(read):
    """A local cache failure degrades to a miss; it never skips a provider stage."""
    try:
        return read()
    except Exception:  # noqa: BLE001 - the cache is an optimisation, never an authority
        return None


class Observation:
    def __init__(self, provider, start, *, clock=time.monotonic, knowledge=None):
        self.provider = provider
        self.knowledge = knowledge
        self._key = None
        self._session = None  # (receiver, last proven integer media_session_id)
        self.generation = 0
        # One superseded provider call may still be unwinding. Reserve a second
        # bounded slot so the current stream need not wait for that network I/O.
        self._resolver = DurationResolver(self._lookup, start, generation_aware=True,
                                          max_inflight=2, negative_ttl=2.0,
                                          negative_ttl_max=60.0, clock=clock)

    def _lookup(self, identity, generation):
        key = self._key
        if key is None or key[1] != identity or generation != self.generation:
            return None
        _receiver, _identity, _session, query, youtube_id, network, finite_hint = key
        cancelled = lambda: generation != self.generation  # noqa: E731
        from media_knowledge import identity_key
        cache = self.knowledge
        video_key = identity_key(youtube_id) if youtube_id else None
        seconds = _quiet(lambda: cache.get(video_key)) if cache is not None and video_key else None
        if not _valid_duration(seconds) and cache is not None and video_key and finite_hint and not cancelled():
            seconds = _quiet(lambda: cache.remembered_video_duration(video_key))
        if (not _valid_duration(seconds) and youtube_id and not cancelled()
                and callable(getattr(self.provider, "youtube_duration", None))):
            try:
                seconds = self.provider.youtube_duration(youtube_id, cancelled)
                if cache is not None and _valid_duration(seconds) and not cancelled():
                    _quiet(lambda: cache.put(video_key, seconds))
            except Exception:  # noqa: BLE001 - a failing provider must not prevent the next qualified stage
                pass
        local = getattr(self.provider, "library_duration", None)
        if not _valid_duration(seconds) and query and callable(local) and not cancelled():
            try:
                seconds = local(query, cancelled)  # local library: no third party, no consent
            except Exception:  # noqa: BLE001 - a failing index must not prevent the next stage
                pass
        if not _valid_duration(seconds) and query and cache is not None and not cancelled():
            seconds = _quiet(lambda: cache.title_duration(query))
        if not _valid_duration(seconds) and query and network and not cancelled():
            lookup = getattr(self.provider, "title_duration", None)
            if callable(lookup):
                seconds = lookup(query, cancelled)
                if cache is not None and _valid_duration(seconds) and not cancelled():
                    _quiet(lambda: cache.put_title(query, seconds))
        if not _valid_duration(seconds) or cancelled():
            return None
        return ExternalDuration(identity, generation, seconds)

    def reset(self):
        if self._key is not None:
            self._key, self._session = None, None
            self.generation += 1

    def _observed_session(self, info, receiver):
        """The sample's receiver session; a sparse poll that omits it repeats the last one."""
        session = info.get("media_session_id")
        if type(session) is int and session > 0:
            self._session = (receiver, session)
        elif "media_session_id" in info:
            return None  # explicitly reported as absent: a distinct epoch
        return self._session[1] if self._session is not None and self._session[0] == receiver else None

    def observe(self, info, receiver, *, enabled, title_enabled=False, request=True):
        from playback_state import external_is_mirroring
        youtube_id = external_video_identity(info) if enabled and not external_is_mirroring(info) else None
        local = callable(getattr(self.provider, "library_duration", None))
        query = external_title_query(info) if (title_enabled or local or self.knowledge is not None) else None
        identity = youtube_id or (external_title_identity(info) if query else None)
        media_session = self._observed_session(info, receiver) if isinstance(info, dict) else None
        finite_hint = bool(youtube_id and isinstance(info, dict) and info.get("stream_type") == "BUFFERED")
        key = (receiver, identity, media_session, query, youtube_id, bool(title_enabled), finite_hint) if identity else None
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


def label(info, total, provenance, *, catalogue_runtime=0.0):
    from playback_state import external_length_label

    if provenance == "mirroring":
        if catalogue_runtime > 0:
            text = external_length_label({"duration": catalogue_runtime})
            return f"{text} film runtime (estimated)"
        return "Tab mirroring"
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


def _base_provider(window):
    current = getattr(window, "_portal", None)
    return getattr(getattr(current, "server", None), "link_readiness_provider", None)


def _provider(window, base):
    """Stable wrapper adding the local-library stage when an index exists."""
    wrapper = getattr(window, "_external_duration_provider", None)
    if wrapper is None or wrapper.base is not base:
        from library_runtime import LibraryDurationProvider

        wrapper = window._external_duration_provider = LibraryDurationProvider(
            base, lambda: getattr(window, "_library_indexer", None))
    return wrapper


def observe_window(window, info, *, submit):
    """Called on the control owner only; never contact a provider synchronously."""
    cfg = getattr(window, "cfg", {})
    enabled = cfg.get(LOOKUP_KEY, DEFAULTS[LOOKUP_KEY]) is True
    title_enabled = cfg.get(TITLE_LOOKUP_KEY, DEFAULTS[TITLE_LOOKUP_KEY]) is True
    base = _base_provider(window)
    local = callable(getattr(getattr(window, "_library_indexer", None), "search_rows", None))
    if not ((enabled and callable(getattr(base, "youtube_duration", None)))
            or (title_enabled and callable(getattr(base, "title_duration", None))) or local):
        reset_window(window)
        return None, None
    provider = _provider(window, base)
    observer = getattr(window, "_external_duration_observation", None)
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
    provider = getattr(window, "_external_duration_provider", None)
    if (observer is None or clock is None or provider is None
            or observer.provider is not provider or provider.base is not _base_provider(window)):
        return
    info = window.device_info
    enabled = window.cfg.get(LOOKUP_KEY, DEFAULTS[LOOKUP_KEY]) is True
    metadata, generation = observer.observe(
        info, window._device(), enabled=enabled,
        title_enabled=window.cfg.get(TITLE_LOOKUP_KEY, DEFAULTS[TITLE_LOOKUP_KEY]) is True, request=False)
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
