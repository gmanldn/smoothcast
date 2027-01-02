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


def external_metadata_query(info, *, allowed):
    if not allowed or not isinstance(info, dict):
        return None
    metadata = info.get("media_metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    mime = info.get("content_type")
    audio = type(metadata.get("metadataType")) is int and metadata["metadataType"] == 4
    audio = audio or (isinstance(mime, str)
                      and mime.split(";", 1)[0].strip().lower().startswith("audio/"))
    if audio:
        title = metadata.get("title") or info.get("title")
        artist = metadata.get("artist")
        album = metadata.get("albumName") or ""
        if (isinstance(title, str) and 1 <= len(title.strip()) <= 120
                and isinstance(artist, str) and 1 <= len(artist.strip()) <= 120
                and isinstance(album, str) and len(album) <= 120
                and all(ch.isprintable() and ch not in "/\\:@" for ch in title + artist + album)):
            return ("music", " ".join(title.split()), " ".join(artist.split()), " ".join(album.split()))
    return external_title_query(info)


class Observation:
    def __init__(self, provider, start, *, clock=time.monotonic, knowledge=None, metadata_cache=None):
        self.provider = provider
        self.knowledge = knowledge
        self.metadata_cache = metadata_cache
        self._key = None
        self.generation = 0
        self._absent: tuple[int, str | None] = (0, None)
        # One superseded provider call may still be unwinding. Reserve a second
        # bounded slot so the current stream need not wait for that network I/O.
        self._resolver = DurationResolver(self._lookup, start, generation_aware=True,
                                          max_inflight=2, negative_ttl=2.0,
                                          negative_ttl_max=60.0, clock=clock,
                                          result_ttl=self._result_ttl)

    def _result_ttl(self, result):
        """Cap the worker's positive cache by catalogue evidence freshness."""
        cache = self.metadata_cache
        if cache is None:
            return None
        from external_metadata_cache import TTL, _SPARSE_RECHECK

        rich = result.rich_metadata
        key = self._key
        network = bool(key and key[3] and key[5])
        caps = []
        if network and (not rich or (rich.get("kind") == "film"
                                     and (not rich.get("description") or not rich.get("genres")))):
            caps.append(_SPARSE_RECHECK)
        if isinstance(rich, dict):
            now = cache.clock()
            expiry = rich.get("expires_at")
            if type(expiry) in (float, int):
                caps.append(expiry - now)
            stamps = rich.get("field_observed_at")
            if isinstance(stamps, dict):
                caps.extend(stamp + TTL - now for stamp in stamps.values()
                            if type(stamp) in (float, int))
        return min(caps) if caps else None

    def _lookup(self, identity, generation):
        key = self._key
        if key is None or key[1] != identity or generation != self.generation:
            return None
        _receiver, _identity, _session, query, youtube_id, network, finite_hint, _app_session = key
        cancelled = lambda: generation != self.generation  # noqa: E731
        from media_knowledge import identity_key
        cache = self.knowledge
        video_key = identity_key(youtube_id) if youtube_id else None
        seconds = cache.get(video_key) if cache is not None and video_key else None
        seconds_source = "youtube_cache" if _valid_duration(seconds) else None
        if not _valid_duration(seconds) and cache is not None and video_key and finite_hint and not cancelled():
            seconds = cache.remembered_video_duration(video_key)
            if _valid_duration(seconds):
                seconds_source = "youtube_observation"
        if (not _valid_duration(seconds) and youtube_id and not cancelled()
                and callable(getattr(self.provider, "youtube_duration", None))):
            try:
                seconds = self.provider.youtube_duration(youtube_id, cancelled)
                if cache is not None and _valid_duration(seconds) and not cancelled():
                    cache.put(video_key, seconds)
                if _valid_duration(seconds):
                    seconds_source = "youtube_provider"
            except (OSError, ValueError, TimeoutError):
                pass  # provider failure must not prevent the next qualified stage
        local = getattr(self.provider, "library_duration", None)
        if (not _valid_duration(seconds) and query and query[0] != "music"
                and callable(local) and not cancelled()):
            try:
                seconds = local(query, cancelled)  # local library: no third party, no consent
                if _valid_duration(seconds):
                    seconds_source = "local_library"
            except (OSError, ValueError, TimeoutError):
                pass
        from link_acquisition import catalogue_title_metadata
        def lookup_metadata(title_query, is_cancelled):
            lookup = getattr(self.provider, "title_metadata", None)
            base = getattr(self.provider, "base", self.provider)
            if not callable(lookup):
                lookup = getattr(base, "title_metadata", None)
            if callable(lookup):
                return lookup(title_query, is_cancelled)
            return catalogue_title_metadata(title_query, is_cancelled, provider=base)

        from external_metadata_cache import resolve_public_catalogue
        import lookup_reason  # with the first lookup, not at startup
        with lookup_reason.watching() as seen:
            rich = resolve_public_catalogue(query, cache=self.metadata_cache,
                                            lookup=lookup_metadata, cancelled=cancelled, network=network)
        if not cancelled():
            self._absent = generation, None if rich else seen.reason
        if (not _valid_duration(seconds) and isinstance(rich, dict)
                and _valid_duration(rich.get("runtime"))):
            seconds = rich["runtime"]
            seconds_source = "catalogue_metadata"
        if (seconds_source is None and _valid_duration(seconds)):
            seconds_source = "catalogue_duration"
        # Projection of cached catalogue evidence must not renew its lifetime.
        # A fresh direct provider result has no durable field timestamp yet.
        runtime_stamp = (rich.get("field_observed_at", {}).get("runtime")
                         if seconds_source == "catalogue_metadata" and isinstance(rich, dict) else None)
        if (cache is not None and isinstance(rich, dict)
                and isinstance(rich.get("identity_id"), str)
                and _valid_duration(seconds)
                and seconds_source in {"catalogue_metadata", "catalogue_duration"}
                and not cancelled()):
            # The provider estimate belongs to the resolved catalogue identity.
            cache.put(rich["identity_id"], seconds, observed_at=runtime_stamp)
        if (cache is not None and query and query[0] != "music" and _valid_duration(seconds)
                and seconds_source in {"catalogue_metadata", "catalogue_duration"}
                and not cancelled()):
            cache.put_title(query, seconds, observed_at=runtime_stamp)
        if (not _valid_duration(seconds) and query and query[0] != "music"
                and cache is not None and not cancelled()):
            seconds = cache.title_duration(query)
        if (not _valid_duration(seconds) and query and query[0] != "music"
                and network and not cancelled()):
            lookup = getattr(self.provider, "title_duration", None)
            if callable(lookup):
                seconds = lookup(query, cancelled)
                if _valid_duration(seconds):
                    seconds_source = "catalogue_duration"
                if (cache is not None and isinstance(rich, dict)
                        and isinstance(rich.get("identity_id"), str)
                        and _valid_duration(seconds) and not cancelled()):
                    cache.put(rich["identity_id"], seconds)
                if cache is not None and _valid_duration(seconds) and not cancelled():
                    cache.put_title(query, seconds)
        if (not _valid_duration(seconds) and not rich) or cancelled():
            return None
        return ExternalDuration(identity, generation, seconds if _valid_duration(seconds) else 0.0, rich)

    def absent_reason(self):
        """Why the current title has no catalogue details, from the closed set, or None."""
        generation, reason = self._absent
        return reason if self._key is not None and generation == self.generation else None

    def reset(self):
        if self._key is not None:
            self._key = None
            self.generation += 1

    def observe(self, info, receiver, *, enabled, title_enabled=False, request=True):
        from playback_state import external_is_mirroring
        youtube_id = external_video_identity(info) if enabled and not external_is_mirroring(info) else None
        local = callable(getattr(self.provider, "library_duration", None))
        query = external_metadata_query(
            info, allowed=bool(title_enabled or local or self.knowledge is not None))
        identity = youtube_id or (external_title_identity(info) if query else None)
        media_session = info.get("media_session_id") if isinstance(info, dict) else None
        finite_hint = bool(youtube_id and isinstance(info, dict) and info.get("stream_type") == "BUFFERED")
        app_session = info.get("receiver_session_id") if isinstance(info, dict) else None
        key = ((receiver, identity, media_session, query, youtube_id, bool(title_enabled), finite_hint, app_session)
               if identity else None)
        if key != self._key:
            self._key = key
            self.generation += 1
        provenance = external_display_duration(info)[1]
        if key is None or provenance == "live" or (provenance == "receiver" and self.metadata_cache is None):
            return None, self.generation      # a receiver-reported length is only looked up to enrich metadata
        if request:
            self._resolver.request(identity, self.generation)
        result = self._resolver.get(identity, self.generation)
        if result is None and self.knowledge is not None:
            from media_knowledge import identity_key
            # Exact public video or film/episode only. Bare titles require the
            # background ambiguity check across editions. The worker still
            # runs and can replace a title estimate with a local library match.
            exact = identity_key(youtube_id, query)
            seconds = self.knowledge.peek(exact)
            if _valid_duration(seconds):
                result = ExternalDuration(identity, self.generation, seconds)
        return result, self.generation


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
