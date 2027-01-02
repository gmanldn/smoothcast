"""Another app's cast on the bound receiver, for the windowless core (#3920). GTK-free.

The GTK cutover (9843da856) removed the desktop's external-playback observation
(``cast_discovery._detect_external``) with no daemon replacement, so the web Live
screen could not see YouTube, Netflix or another phone casting to the receiver.
This module re-hosts it from the pure pieces that survived the cutover:
``playback_state.external_*`` (title, details, display clock, duration and its
provenance) and ``external_duration_observation`` (the optional duration lookups,
gated by the ``external_duration_lookup`` / ``external_title_duration_lookup``
room settings, both on by default).

``ExternalPlayback`` is fed one receiver sample at a time and publishes the
``status["external"]`` contract::

    {"title", "app", "art", "position", "duration", "duration_label",
     "duration_provenance", "paused", "can_pause", "can_seek", "can_stop",
     "volume", "receiver", "details"}

(``None`` for unknown). Ownership is never inferred from the app id (the default
media receiver is shared by many senders) or a matching title: playback is ours
only while the core owns the room; a sample still showing our last stream right
after our own stop/finish is ours too, never someone else's. ``ExternalWatch``
is the bounded observation loop the hosted portal runs on the task runtime.
"""
from __future__ import annotations

import json
import math
import re
import threading
import time
from collections.abc import Callable

import cast_first_paint
import castctl
import external_devices
from external_devices import reported_app_presence
import external_duration_observation as observation
import media_knowledge
import playback_state
import sender_metadata
import store
from config_defaults import DEFAULTS

EXTERNAL_STATES = frozenset({"PLAYING", "PAUSED", "BUFFERING"})
OWN_GRACE = 4.0          # seconds a content-less sample after our own playback stays ours
ACTIVE_INTERVAL = 1.5    # observation cadence while external media plays (DLNA poller's)
IDLE_INTERVAL = 5.0      # cadence while the receiver shows nothing external
APP_PRESENCE_TTL = 15.0  # app-only evidence is never a playback clock
PAUSED_TTL = 600.0       # owner 2026-12-23: another app's paused card leaves after 10 minutes
# #4000: after a transport command, read sooner and follow the receiver while it settles
# (a bounded burst: these are real reads); near a track's end, read just after it ends.
COMMAND_SETTLE = 0.25
FOLLOW_INTERVAL = 0.5
FOLLOW_READS = 6
# A new cast or track change: about 4 Hz for its first 5 s, so the name, length and
# playhead settle quickly; then back to ACTIVE_INTERVAL.
NEW_MEDIA_INTERVAL = 0.25
NEW_MEDIA_READS = 20
END_MARGIN = 0.25
CMD_PAUSE, CMD_SEEK = 1, 2  # Cast supportedMediaCommands bits

CONTRACT_KEYS = ("title", "app", "art", "position", "duration", "duration_label",
                 "duration_provenance", "paused", "can_pause", "can_seek", "can_stop",
                 "volume", "receiver")


def _public_https(url: object) -> str | None:
    """Artwork goes to every guest's browser: only an https URL on a public DNS name,
    never a LAN address, an IP literal, a ``.local`` name or embedded credentials."""
    if not isinstance(url, str) or len(url) > 2048 or not url.startswith("https://"):
        return None
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        parts.port  # noqa: B018 - raises ValueError on a malformed port
    except ValueError:
        return None
    if (not host or "." not in host or parts.username or parts.password
            or host.endswith((".local", ".lan", ".home", ".internal", ".localhost"))
            or host.replace(".", "").isdigit() or ":" in host):
        return None
    return url


def _art(info: dict) -> str | None:
    meta = info.get("media_metadata")
    images = meta.get("images") if isinstance(meta, dict) else None
    for image in images if isinstance(images, list) else ():
        url = _public_https(image.get("url") if isinstance(image, dict) else None)
        if url:
            return url
    return None


def _reported_seconds(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        seconds = float(value)
    except OverflowError:  # an integer too large for a float is not a position
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def capabilities(info: dict, provenance: str) -> tuple[bool, bool]:
    """``(can_pause, can_seek)`` from receiver evidence only.

    Cast reports ``supportedMediaCommands``; without it pause is offered (as the
    desktop did) and seek needs a receiver-reported length and position. A provider
    or estimated length never makes another app's stream seekable."""
    live = str(info.get("stream_type") or "").upper() == "LIVE"
    position = _reported_seconds(info.get("current_time"))
    seekable = (provenance == "receiver" and position is not None and not live)
    commands = info.get("supported_media_commands")
    if type(commands) is int:
        return bool(commands & CMD_PAUSE), bool(commands & CMD_SEEK) and seekable
    return True, seekable


_IDENTITY_METADATA_GROUPS = (
    ("seriesTitle", "series_title"),
    ("season", "seasonNumber"),
    ("episode", "episodeNumber"),
    ("metadataType",),
    ("releaseDate",),
)


def _identity_metadata_conflicts(previous: dict, current: dict) -> bool:
    """Explicit partial identity evidence wins over inherited metadata."""
    for group in _IDENTITY_METADATA_GROUPS:
        old = [previous[key] for key in group if key in previous]
        new = [current[key] for key in group if key in current]
        if group[0] in {"season", "episode"}:
            # The protocol accepts both integer and decimal-string episode fields.
            def normalize(value):
                if type(value) is int:
                    return value
                if isinstance(value, str) and re.fullmatch(r"[0-9]{1,3}", value):
                    return int(value)
                return value
            old, new = list(map(normalize, old)), list(map(normalize, new))
        if any(type(a) is not type(b) or a != b for a in old for b in new):
            return True
    return False


def _continuous_metadata(previous, current):
    """Retain identity evidence across partial samples of a proven media session.

    Live time, commands and volume are never carried forward. Confirmed finite
    duration can survive a sparse report of the same proven media session.
    Mirroring may change source tabs without changing its transport session.
    """
    if (not previous or playback_state.external_is_mirroring(previous)
            or playback_state.external_is_mirroring(current)):
        return current
    session = current.get("media_session_id")
    content, app = current.get("content_id"), current.get("app_id")
    if (type(session) is not int or session <= 0
            or not isinstance(content, str) or not content
            or not isinstance(app, str) or not app
            or current.get("receiver_session_id") != previous.get("receiver_session_id")
            or (session, content, app) != (previous.get("media_session_id"),
                                          previous.get("content_id"), previous.get("app_id"))):
        return current
    old_title = playback_state._sender_media_title(previous)
    new_title = playback_state._sender_media_title(current)
    old_query = playback_state.external_title_query(previous)
    new_query = playback_state.external_title_query(current)
    # A sparse same-title sample can lose structured episode/year fields.
    # A different structured query, however, is positive identity evidence:
    # even a receiver that reuses its session/content ID must not inherit the
    # old programme's artwork or measured length in that case.
    same_titled_sparse = bool(old_query and new_query and old_title
                             and old_title == new_title
                             and old_query[0] in {"film", "episode"}
                             and new_query[0] == "programme")
    if (new_title and new_title != old_title) or (
            new_query and new_query != old_query and not same_titled_sparse):
        return current
    if not old_title and not old_query:
        return current
    result = dict(current)
    prior_meta = previous.get("media_metadata")
    next_meta = current.get("media_metadata")
    meta = dict(next_meta) if isinstance(next_meta, dict) else {}
    if isinstance(prior_meta, dict):
        if _identity_metadata_conflicts(prior_meta, meta):
            return current
        for group in _IDENTITY_METADATA_GROUPS:
            if not any(key in meta for key in group):
                for key in group:
                    if key in prior_meta:
                        meta[key] = prior_meta[key]
        for key in ("subtitle", "artist", "albumName", "width", "height", "images"):
            if key not in meta and key in prior_meta:
                meta[key] = prior_meta[key]
        if "genre" not in meta and "genre" in prior_meta:
            genre = prior_meta["genre"]
            if isinstance(genre, str) and len(genre) <= 256:
                meta["genre"] = genre
            elif isinstance(genre, list):
                bounded = [value for value in genre[:3]
                           if isinstance(value, str) and len(value) <= 256]
                if bounded:
                    meta["genre"] = bounded
    if not new_title and old_title:
        meta["title"] = old_title
    if meta:
        result["media_metadata"] = meta
    # The receiver adapter emits these as typed facts beside media_metadata.
    # Keep them across sparse status pushes only under the same session fence;
    # live position, commands and volume remain observations of the current push.
    for key in ("content_type", "width", "height", "size_bytes", "bitrate_bps", "frame_rate",
                "sample_rate_hz", "audio_channels", "video_codec", "audio_codec"):
        if key not in result and key in previous:
            result[key] = previous[key]
    # A sparse status push is not a new source. Preserve the last measured
    # length only under the exact session fence above; explicit zero, a new
    # duration, a live transition or an out-of-range position wins.
    prior_length = _reported_seconds(previous.get("duration"))
    position = _reported_seconds(current.get("current_time"))
    if (current.get("duration") is None and prior_length
            and prior_length <= playback_state.MAX_EXTERNAL_RUNTIME
            and str(previous.get("stream_type") or "").upper() != "LIVE"
            and str(current.get("stream_type") or "").upper() != "LIVE"
            and (position is None or position <= prior_length)):
        result["duration"] = prior_length
    return result


def _acquisition_identity(info):
    """Only validated public video IDs and parsed catalogue queries leave the owner."""
    video = None if playback_state.external_is_mirroring(info) else playback_state.external_video_identity(info)
    query = playback_state.external_title_query(info)
    search = None
    if query:
        kind, name, first, second = query
        search = (f"{name} ({first})" if kind == "film" else
                  f"{name} S{first:02d}E{second:02d}" if kind == "episode" else name)
    return {"youtube_id": video, "query": search}


MAX_MANUAL_SECONDS = 7 * 86400.0


class ExternalPlayback:
    """Pure-ish model: samples in, contract out. Duration lookups run on ``submit``."""

    def __init__(self, *, cfg: Callable[[], dict] = dict,
                 provider: Callable[[], object] = lambda: None,
                 indexer: Callable[[], object] = lambda: None,
                 submit: Callable[..., object] | None = None,
                 on_change: Callable[[], None] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time) -> None:
        self.cfg, self.provider, self.indexer = cfg, provider, indexer
        # Receiver -> [what paused, wall time]; on disk so update restarts keep counting.
        self._wall, self._pause_file = wall, None
        self._paused: dict[str, list] = {}
        self._submit = submit or _submit_background
        self.on_change = on_change
        self._clock = clock
        self._lock = threading.RLock()
        self.duration_cache: media_knowledge.MediaKnowledge | None = None
        self._metadata_cache = None
        self._harvester = None
        self._observer: observation.Observation | None = None
        self._wrapper = None
        self._own_content: str | None = None
        self._own_until = -math.inf
        self._sender = sender_metadata.SenderMetadataBridge(self._clock)
        self._sender_catalogue_inflight = None
        self.sender_confirmed_lookup = None
        self.sender_confirmed_epoch = lambda: None
        self._reset()

    def _reset(self) -> None:
        self._sender.revoke()
        self._sender_catalogue_key = None
        self._sender_catalogue_record = None
        self._sender_catalogue_reason: str | None = None
        self._details_reason: str | None = None
        self._reason_waiting = False  # a new reason goes out with the next read, not by itself
        self._sender_catalogue_memory_epoch = None
        self._sender_catalogue_retry_at = 0.0
        self._sender_catalogue_expires_at = 0.0
        self._manual: dict | None = None
        self._info: dict | None = None
        self._app_presence: dict | None = None
        self._app_seen = -math.inf
        self._receiver = ""
        self._receiver_label = ""
        self._state = ""
        self._tracker = None
        self._sample_key: tuple | None = None
        self._total, self._provenance, self._label = 0.0, "unknown", None
        self._mirror_catalogue_runtime = 0.0
        self._duration_current = False
        self._rich_metadata: dict | None = None
        self._rich_identity = None

    # -- paused expiry ------------------------------------------------------------
    def remember_pauses(self, path) -> None:
        """Keep pause start times in *path* across daemon restarts."""
        self._pause_file = path
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            self._paused = {str(k): [str(v[0]), float(v[1])] for k, v in saved.items()}
        except (OSError, ValueError, TypeError, AttributeError, IndexError, KeyError, RecursionError):
            self._paused = {}

    def _pause_expired(self, receiver: str, state: str, info: dict) -> bool:
        """True once the same media has sat paused for ``PAUSED_TTL``."""
        known = self._paused.get(receiver)
        if state == "BUFFERING":
            return False
        if state != "PAUSED":
            if known is None:
                return False
            del self._paused[receiver]
        else:
            what = repr((info.get("app_id"), info.get("content_id"), info.get("media_session_id"),
                         playback_state.external_title_identity(info)))
            if known is not None and known[0] == what:
                return self._wall() - known[1] >= PAUSED_TTL
            self._paused[receiver] = [what, self._wall()]
        if self._pause_file is not None:
            try:
                store.replace_bytes(self._pause_file, json.dumps(self._paused).encode("utf-8"))
            except OSError:
                pass  # the timer still runs in memory
        return False

    # -- observation ------------------------------------------------------------
    def active(self, receiver: str | None = None) -> bool:
        with self._lock:
            return self._info is not None and (receiver is None or receiver == self._receiver)

    def playing(self) -> bool:
        with self._lock:
            return self._info is not None and self._state in {"PLAYING", "BUFFERING"}

    def clear(self) -> bool:
        """Forget external playback; True when that changed what is published."""
        with self._lock:
            was = self._info is not None or self._app_presence is not None
            self._reset()
            if self._observer is not None:
                self._observer.reset()
            return was

    def app_presence(self) -> dict | None:
        """Read-only app hint; never enters active(), receiver() or snapshot()."""
        with self._lock:
            if self._app_presence is None or not 0 <= self._clock() - self._app_seen < APP_PRESENCE_TTL:
                return None
            return dict(self._app_presence)

    def receiver(self) -> str | None:
        """The observed receiver's key (port name) while external media plays."""
        with self._lock:
            return self._receiver if self._info is not None else None

    def remaining(self) -> float | None:
        """Seconds of source time left at the playing rate, or None when unknown or not playing."""
        with self._lock:
            if self._info is None or self._state != "PLAYING" or self._tracker is None or self._total <= 0:
                return None
            position = self._tracker.value()
            rate = self._tracker.rate if isinstance(self._tracker.rate, (int, float)) and self._tracker.rate > 0 else 1.0
            return None if position is None else max(0.0, (self._total - position) / rate)

    def media_key(self) -> tuple | None:
        """Observation cadence key, not a receiver ownership or sender-pairing fence."""
        with self._lock:
            if self._info is None:
                return None
            info = self._info
            content = info.get("content_id")
            # Mirroring can switch source tabs within one transport session.
            # Content-less renderers can similarly change tracks without a new ID.
            source = (playback_state.external_title_identity(info)
                      if playback_state.external_is_mirroring(info) or not content else None)
            return (self._receiver, content, info.get("media_session_id"), source,
                    info.get("receiver_session_id"))

    def bind_sender(self) -> str | None:
        """Internal pairing hook: caller must authenticate and obtain sender consent."""
        with self._lock:
            token = self._sender.bind(sender_metadata.mirror_key(self._receiver, self._info))
        if self.on_change is not None:
            self.on_change()
        return token

    def report_sender(self, token, sequence, payload) -> bool:
        """Observe source metadata only; cannot command or acquire the receiver."""
        with self._lock:
            key = sender_metadata.mirror_key(self._receiver, self._info)
            accepted = self._sender.accept(token, key, sequence, payload)
            if accepted and self._manual is not None and self._manual["key"] != self._stream_key(self._receiver, self._info):
                self._manual = None
        if accepted:
            self._schedule_sender_catalogue(token)
            if self.on_change is not None:
                self.on_change()
        return accepted

    def _sender_catalogue_identity(self):
        """Current consented source identity; never infer it from the receiver name."""
        key = sender_metadata.mirror_key(self._receiver, self._info)
        source = self._sender.view(key)
        query = playback_state.external_title_query({"title": source["title"]}) if source else None
        return key, query

    def _sender_catalogue_enabled(self):
        from settings import ExternalLookupSettings
        return ExternalLookupSettings.from_config(self.cfg() or {}).title

    def _public_metadata_cache(self):
        """Receiver and sender workers use the same durable public cache."""
        cache_path = getattr(self.duration_cache, "path", None)
        if cache_path is None:
            self._metadata_cache = None
        elif self._metadata_cache is None or self._metadata_cache.path != cache_path:
            from external_metadata_cache import MetadataCache
            self._metadata_cache = MetadataCache(cache_path)
        return self._metadata_cache

    def _sender_catalogue_deadlines(self, record, cache, remembered):
        """Convert original catalogue evidence age to bounded monotonic deadlines."""
        from external_duration import DEFAULT_TTL
        from external_metadata_cache import TTL, _SPARSE_RECHECK

        now = self._clock()
        if remembered:
            return math.inf, math.inf  # separately fenced by the room memory epoch
        lifetime = DEFAULT_TTL
        if cache is not None:
            wall = cache.clock()
            expiry = record.get("expires_at")
            if type(expiry) in (int, float):
                lifetime = min(lifetime, expiry - wall)
            stamps = record.get("field_observed_at")
            if isinstance(stamps, dict):
                lifetime = min([lifetime] + [stamp + TTL - wall for stamp in stamps.values()
                                            if type(stamp) in (int, float)])
        expiry = now + max(0.0, lifetime)
        sparse = (record.get("kind") == "film"
                  and (not record.get("description") or not record.get("genres")))
        retry = min(expiry, now + _SPARSE_RECHECK) if sparse else expiry
        return retry, expiry

    def _schedule_sender_catalogue(self, token):
        with self._lock:
            key, query = self._sender_catalogue_identity()
            if not query or not self._sender_catalogue_enabled() or not self._sender.owns(token):
                return
            identity = (token, key, query)
            if (self._sender_catalogue_memory_epoch is not None
                    and self._sender_catalogue_memory_epoch != self.sender_confirmed_epoch()):
                self._sender_catalogue_record = None
                self._sender_catalogue_memory_epoch = None
                self._sender_catalogue_retry_at = 0.0
            same = identity == self._sender_catalogue_key
            if same and self._clock() < self._sender_catalogue_retry_at:
                return
            if self._sender_catalogue_inflight is not None:
                if self._sender_catalogue_key != identity:
                    self._sender_catalogue_key = None
                    self._sender_catalogue_record = None
                return
            cache = self._public_metadata_cache()
            attempt = self._sender_catalogue_inflight = object()
            self._sender_catalogue_key = identity
            if not same:
                self._sender_catalogue_record = self._sender_catalogue_reason = None
                self._sender_catalogue_memory_epoch = None
                self._sender_catalogue_expires_at = 0.0
            self._sender_catalogue_retry_at = self._clock() + 60

        def cancelled():
            with self._lock:
                return (self._sender_catalogue_inflight is not attempt
                        or self._sender_catalogue_key != identity or not self._sender.owns(token)
                        or self._sender_catalogue_identity() != (key, query)
                        or not self._sender_catalogue_enabled())

        result = [None, None]
        seen = []

        def work():
            if cancelled():
                return
            if callable(self.sender_confirmed_lookup) and query[0] in {"film", "episode"}:
                row, epoch = self.sender_confirmed_lookup(query)
                if row is not None:
                    result[:] = [dict(row, remembered=True), epoch]
                    return
            from external_metadata_cache import resolve_public_catalogue
            from link_acquisition import catalogue_title_metadata

            def lookup(title_query, is_cancelled):
                return catalogue_title_metadata(title_query, is_cancelled, provider=self.provider())

            import lookup_reason
            with lookup_reason.watching() as watch:
                result[0] = resolve_public_catalogue(query, cache=cache, lookup=lookup,
                                                     cancelled=cancelled, network=True)
            seen.append(watch.reason)

        def done():
            with self._lock:
                valid = not cancelled()
                if self._sender_catalogue_inflight is attempt:
                    self._sender_catalogue_inflight = None
                if not valid:
                    return
                if result[1] is not None and result[1] != self.sender_confirmed_epoch():
                    return
                previous, previous_reason = self._sender_catalogue_record, self._sender_catalogue_reason
                self._sender_catalogue_record = result[0]
                self._sender_catalogue_reason = seen[0] if seen and not result[0] else None
                self._reason_waiting = self._reason_waiting or previous_reason != self._sender_catalogue_reason
                self._sender_catalogue_memory_epoch = result[1]
                if result[0]:
                    retry, expiry = self._sender_catalogue_deadlines(result[0], cache, result[1] is not None)
                    self._sender_catalogue_expires_at = expiry
                    self._sender_catalogue_retry_at = max(self._clock() + 1, retry)
                else:
                    # A missing result may be an ambiguous alias: never keep it as a match.
                    self._sender_catalogue_expires_at = 0.0
                    self._sender_catalogue_retry_at = self._clock() + 60
            if previous != result[0] and self.on_change is not None:
                self.on_change()

        try:
            if self._submit(work, done=done) is False:
                done()
        except (OSError, RuntimeError):
            done()

    def sender_session(self) -> str | None:
        """Opaque fingerprint of the mirror session a sender may pair with, else None."""
        with self._lock:
            return sender_metadata.fingerprint(sender_metadata.mirror_key(self._receiver, self._info))

    def revoke_sender(self, token: str | None = None) -> None:
        """Drop the lease; with a token, only when that token holds it."""
        with self._lock:
            changed = (token is None or self._sender.owns(token)) and self._sender.revoke()
            if changed and self._manual is not None and self._manual["key"] != self._stream_key(self._receiver, self._info):
                self._manual = None
        if changed and self.on_change is not None:
            self.on_change()

    # -- an identity the person confirmed for an unrecognised stream (#4241) ----------
    def _stream_key(self, receiver: str, info: dict | None) -> tuple | None:
        if not isinstance(info, dict) or not receiver:
            return None
        source = self._sender.view(sender_metadata.mirror_key(receiver, info))
        return (receiver, info.get("app_id"), info.get("receiver_session_id"),
                info.get("media_session_id"), info.get("content_id"), source.get("title") if source else None)

    def identity_session(self) -> str | None:
        """Opaque name of the stream a confirmed identity would attach to, else None."""
        with self._lock:
            return sender_metadata.fingerprint(self._stream_key(self._receiver, self._info))

    def observed_runtime(self) -> float | None:
        """The receiver-reported total length in seconds, used only to rank catalogue matches."""
        with self._lock:
            runtime = playback_state.external_runtime(self._info)
            return float(runtime[1]) if runtime else None

    def needs_identity(self) -> bool:
        """True when nothing the receiver or a paired tab reports identifies the media."""
        with self._lock:
            info = self._info
            return (info is not None
                    and (self._manual is None or self._manual["key"] != self._stream_key(self._receiver, info))
                    and self._sender.view(sender_metadata.mirror_key(self._receiver, info)) is None
                    and playback_state.external_video_identity(info) is None
                    and playback_state.external_title_query(info) is None)

    def confirm_identity(self, session, title: str, query, runtime, artwork=None, position=None) -> bool:
        """Attach a person-confirmed title (and catalogue length) to this stream only."""
        with self._lock:
            key = self._stream_key(self._receiver, self._info)
            if key is None or sender_metadata.fingerprint(key) != session:
                return False
            elapsed = self._tracker.value() if self._tracker is not None else None
            # Where the person says the film is now; otherwise count from the cast's start.
            start = (float(position) if type(position) in (int, float) and runtime
                     and 0 <= position <= runtime else elapsed or 0.0)
            self._manual = dict(key=key, title=title, query=query, runtime=runtime, artwork=artwork,
                                at=start, since=self._clock() if self._state == "PLAYING" else None,
                                explicit_position=type(position) in (int, float) and bool(runtime)
                                and 0 <= position <= runtime)
        if self.on_change is not None:
            self.on_change()
        return True

    def _manual_position(self, now: float) -> float:
        """The confirmed film's estimated second: it runs only while the receiver plays."""
        manual = self._manual
        moved = now - manual["since"] if manual["since"] is not None else 0.0
        return min(max(0.0, manual["at"] + moved), manual["runtime"] or MAX_MANUAL_SECONDS)

    def forget_identity(self) -> None:
        with self._lock:
            changed, self._manual = self._manual is not None, None
        if changed and self.on_change is not None:
            self.on_change()

    def muted(self) -> bool | None:
        with self._lock:
            muted = (self._info or {}).get("volume_muted")
            return muted if isinstance(muted, bool) else None

    def harvest(self, info: dict | None) -> None:
        """Learn passive media facts without changing the room's foreground state."""
        if not isinstance(info, dict) or castctl.player_state(info) not in EXTERNAL_STATES:
            return
        with self._lock:
            if self.duration_cache is None:
                return
            from external_media_harvest import ExternalHarvester
            if self._harvester is None or self._harvester.store is not self.duration_cache:
                self._harvester = ExternalHarvester(self.duration_cache, self._submit)
            harvester = self._harvester
        harvester.observe(info)

    def observe(self, receiver: str, info: dict | None, *, ours: bool, label: str = "", own: str = "") -> bool:
        """Feed one sample of the bound receiver; True when the published contract changed.

        ``own`` is the stream we last sent it: one that ended between two samples was never seen playing."""
        now = self._clock()
        with self._lock:
            if ours:
                content = info.get("content_id") if isinstance(info, dict) else None
                if isinstance(content, str) and content:
                    self._own_content = content
                self._own_until = now + OWN_GRACE
                return self.clear()
            state = castctl.player_state(info)
            if state == "IDLE":
                self._own_content = None  # our last stream is over on the receiver
            if state not in EXTERNAL_STATES or not isinstance(info, dict):
                presence = reported_app_presence(info, label or receiver)
                previous = self._app_presence
                had_media = self._info is not None
                self.clear()
                if presence is not None and now >= self._own_until:
                    self._app_presence, self._app_seen = presence, now
                return had_media or previous != self._app_presence
            content = info.get("content_id")
            content = content if isinstance(content, str) and content else None
            if content is not None and content == own:
                self._own_content = own
            if (self._own_content is not None and content == self._own_content) or (
                    content is None and now < self._own_until):
                return self.clear()  # still our stream, seen after our own stop or finish
            self._own_content = None
            if self._pause_expired(receiver, state, info):
                return self.clear()
            before = self.snapshot()
            self._app_presence = None
            self._app_seen = -math.inf
            if self._manual is not None and self._manual["key"] != self._stream_key(receiver, info):
                self._manual = None  # other media: a confirmed title never carries over
            elif self._manual is not None and (state == "PLAYING") != (self._manual["since"] is not None):
                # The receiver paused or resumed: hold or restart the estimated clock there.
                self._manual.update(at=self._manual_position(now), since=now if state == "PLAYING" else None)
            # Retained duration is display evidence, not current transport authority.
            self._duration_current = info.get("duration") is not None
            if receiver == self._receiver:
                info = _continuous_metadata(self._info, info)
            bridge_changed = self._sender.reconcile(sender_metadata.mirror_key(receiver, info))
            self.harvest(info if self._duration_current else {**info, "duration": None})
            metadata, generation = self._lookup(info, receiver)
            observed_meta = info.get("media_metadata")
            observed_meta = observed_meta if isinstance(observed_meta, dict) else {}
            rich_identity = (receiver, playback_state.external_title_identity(info),
                             info.get("app_id"), info.get("media_session_id"),
                             info.get("receiver_session_id"), observed_meta.get("title"),
                             observed_meta.get("artist"), observed_meta.get("albumName"))
            if rich_identity != self._rich_identity:
                self._rich_identity, self._rich_metadata = rich_identity, None
            if metadata is not None and metadata.generation == generation and metadata.rich_metadata:
                self._rich_metadata = dict(metadata.rich_metadata)
            # A pushed status cache repeats one sample until the receiver reports again:
            # keep the running display clock instead of snapping back to that sample.
            # Duration is metadata, not a new position sample. In particular a
            # late receiver length must not rewind an already advancing clock.
            identity = (info.get("app_id"), info.get("media_session_id"), content)
            if not any(identity[1:]):
                identity += (playback_state.external_title_identity(info),)
            identity += (info.get("receiver_session_id"),)
            key = (receiver, state, info.get("current_time"), identity,
                   info.get("playback_rate"))
            fresh = key != self._sample_key or self._tracker is None
            self._info, self._receiver, self._state = dict(info), receiver, state
            self._receiver_label = label or receiver
            self._sample_key = key
            self._total, self._provenance = playback_state.external_display_duration(
                info, metadata, generation=generation)
            if not fresh and self._provenance in {"provider", "estimate"}:
                # Cached receiver samples may lag the projected source time.
                # An estimated length must never rewind a running clock.
                position = self._tracker.value()
                if position is not None and position > self._total:
                    self._total, self._provenance = 0.0, "unknown"
            if fresh:
                self._tracker = playback_state.external_display_clock(
                    info, state, metadata, generation=generation, clock=self._clock)
            else:
                self._tracker.duration = self._total if self._provenance == "receiver" else 0.0
            self._mirror_catalogue_runtime = playback_state.external_mirror_catalogue_duration(info, metadata, generation)
            self._label = observation.label(
                info, self._total, self._provenance, catalogue_runtime=self._mirror_catalogue_runtime)
            after = self.snapshot()
            reason_waiting, self._reason_waiting = self._reason_waiting, False
        # A paused/buffering receiver can seek from another controller. Unlike
        # playing, paused observations are not periodically pushed to the portal.
        stationary_seek = (state != "PLAYING" and before is not None
                           and after is not None and before["position"] != after["position"])
        return bridge_changed or _stable(before) != _stable(after) or stationary_seek or reason_waiting

    def _lookup(self, info: dict, receiver: str):
        """The desktop's ``observe_window`` without a window: never blocks on a provider."""
        cfg = self.cfg() or {}
        enabled = cfg.get(observation.LOOKUP_KEY, DEFAULTS[observation.LOOKUP_KEY]) is True
        title_enabled = cfg.get(observation.TITLE_LOOKUP_KEY,
                                DEFAULTS[observation.TITLE_LOOKUP_KEY]) is True
        base = self.provider()
        local = callable(getattr(self.indexer(), "search_rows", None))
        if not ((enabled and callable(getattr(base, "youtube_duration", None)))
                or title_enabled or local
                or self.duration_cache is not None):
            if self._observer is not None:
                self._observer.reset()
            return None, None
        if self._wrapper is None or self._wrapper.base is not base:
            from library_runtime import LibraryDurationProvider
            self._wrapper = LibraryDurationProvider(base, self.indexer)
        self._public_metadata_cache()
        if (self._observer is None or self._observer.provider is not self._wrapper
                or self._observer.knowledge is not self.duration_cache
                or self._observer.metadata_cache is not self._metadata_cache):
            def start(work):
                return self._submit(work, done=self._refresh)
            self._observer = observation.Observation(
                self._wrapper, start, knowledge=self.duration_cache,
                metadata_cache=self._metadata_cache)
        return self._observer.observe(info, receiver, enabled=enabled, title_enabled=title_enabled)

    def _refresh(self) -> None:
        """A lookup finished: apply its length without moving the observed playhead."""
        with self._lock:
            info, observer, tracker = self._info, self._observer, self._tracker
            if info is None or observer is None or tracker is None:
                return
            cfg = self.cfg() or {}
            metadata, generation = observer.observe(
                info, self._receiver,
                enabled=cfg.get(observation.LOOKUP_KEY, DEFAULTS[observation.LOOKUP_KEY]) is True,
                title_enabled=cfg.get(observation.TITLE_LOOKUP_KEY,
                                      DEFAULTS[observation.TITLE_LOOKUP_KEY]) is True,
                request=False)
            observed_meta = info.get("media_metadata")
            observed_meta = observed_meta if isinstance(observed_meta, dict) else {}
            rich_identity = (self._receiver, playback_state.external_title_identity(info),
                             info.get("app_id"), info.get("media_session_id"),
                             info.get("receiver_session_id"), observed_meta.get("title"),
                             observed_meta.get("artist"), observed_meta.get("albumName"))
            rich_changed = False
            if rich_identity != self._rich_identity:
                self._rich_identity, self._rich_metadata = rich_identity, None
                rich_changed = True
            if metadata is not None and metadata.generation == generation and metadata.rich_metadata:
                rich = dict(metadata.rich_metadata)
                rich_changed = rich != self._rich_metadata or rich_changed
                self._rich_metadata = rich
            reason = observer.absent_reason()
            self._reason_waiting = self._reason_waiting or reason != self._details_reason
            self._details_reason = reason
            total, provenance = playback_state.external_display_duration(
                info, metadata, generation=generation)
            position = tracker.value()
            if provenance in {"provider", "estimate"} and position is not None and position > total:
                if not rich_changed:
                    return  # a stale provider length cannot move the playhead backwards
                total, provenance = self._total, self._provenance
                label = self._label
            else:
                self._mirror_catalogue_runtime = playback_state.external_mirror_catalogue_duration(info, metadata, generation)
                label = observation.label(info, total, provenance,
                                          catalogue_runtime=self._mirror_catalogue_runtime)
            if ((total, provenance, label) == (self._total, self._provenance, self._label)
                    and not rich_changed):
                return
            tracker.duration = total if provenance == "receiver" else 0.0
            self._total, self._provenance = total, provenance
            self._label = label
        if self.on_change is not None:
            self.on_change()

    # -- the published contract ----------------------------------------------------
    def snapshot(self) -> dict | None:
        """``status["external"]``, or None when nothing external plays. Position comes
        from the smooth display clock, read now; no receiver I/O."""
        with self._lock:
            info = self._info
            if info is None:
                return None
            app = info.get("display_name")
            # #4000 ruling 4: the receiver's title wins for external casts, but a
            # generic receiver or app name ("Default Media Receiver") is no title.
            title = cast_first_paint.choose_title(
                None, playback_state._external_title(info), own=False,
                names=(app, self._receiver_label))
            can_pause, can_seek = capabilities(info, self._provenance)
            can_seek = can_seek and self._duration_current
            position = self._tracker.value() if self._tracker is not None else None
            total, provenance, label = self._total, self._provenance, self._label
            if provenance in {"provider", "estimate"} and position is not None and position > total:
                total, provenance, label = 0.0, "unknown", "Length unknown"
            volume = castctl.volume_percent(info) if "volume_level" in info else None
            from portal_cover import external_art_url
            rich = dict(self._rich_metadata) if isinstance(self._rich_metadata, dict) else None
            media_metadata = info.get("media_metadata")
            media_metadata = media_metadata if isinstance(media_metadata, dict) else {}
            detail_parts = [playback_state.external_details(info, length_label=label)]
            if rich:
                first_detail = detail_parts[0]
                artist = rich.get("artist")
                if isinstance(artist, str) and artist and "Artist:" not in first_detail:
                    detail_parts.append("Artist: " + artist)
                album = rich.get("album")
                if isinstance(album, str) and album and "Album:" not in first_detail:
                    detail_parts.append("Album: " + album)
                genres = rich.get("genres")
                if isinstance(genres, list) and genres:
                    detail_parts.append("Genres: " + ", ".join(genres[:3]))
                description = rich.get("description")
                if isinstance(description, str) and description:
                    detail_parts.append(description[:240])
            if not isinstance(rich, dict) or not rich.get("genres"):
                receiver_genres = media_metadata.get("genre")
                genre_values = receiver_genres if isinstance(receiver_genres, list) else [receiver_genres]
                clean_genres = []
                for value in genre_values[:3]:
                    clean = playback_state._external_detail_text(value)
                    if clean and clean not in clean_genres:
                        clean_genres.append(clean)
                if clean_genres:
                    detail_parts.append("Genres: " + ", ".join(clean_genres))
            details = " · ".join(part for part in detail_parts if part)[:480]
            industry_links = []
            if rich:
                imdb_id = rich.get("imdb_id")
                if isinstance(imdb_id, str) and re.fullmatch(r"tt[0-9]{7,10}", imdb_id):
                    industry_links.append({"label": "IMDb", "href": f"https://www.imdb.com/title/{imdb_id}/"})
                provider_id = rich.get("provider_id")
                if type(provider_id) is int and 0 < provider_id <= 2**53 - 1:
                    if rich.get("provider") == "TVmaze":
                        industry_links.append({"label": "TVmaze", "href": f"https://www.tvmaze.com/shows/{provider_id}"})
                    elif rich.get("provider") == "Apple" and rich.get("kind") == "film":
                        industry_links.append({"label": "Apple", "href": f"https://itunes.apple.com/movie/id{provider_id}"})
                    elif (rich.get("provider") == "Apple" and rich.get("kind") == "music"
                          and type(rich.get("collection_id")) is int
                          and 0 < rich["collection_id"] <= 2**53 - 1):
                        industry_links.append({"label": "Apple Music", "href":
                                               f"https://music.apple.com/us/album/id{rich['collection_id']}?i={provider_id}"})
            receiver_year = None
            release = media_metadata.get("releaseDate")
            if (type(media_metadata.get("metadataType")) is int
                    and media_metadata["metadataType"] in {1, 2, 3, 4}
                    and isinstance(release, str)
                    and re.fullmatch(r"(?:19[2-9]|20[0-4])\d(?:-\d{2}-\d{2})?", release)):
                receiver_year = int(release[:4])
            view = {
                "title": title or None,
                "acquisition": _acquisition_identity(info),
                # Preserve the structured edition/episode, including an explicit
                # miss. Display text is not a substitute for receiver metadata.
                "catalogue_identity": (None if playback_state.external_video_identity(info)
                                       else observation.external_metadata_query(info, allowed=True)),
                "artwork": ((rich.get("artwork") if rich else None) or external_art_url(info)),
                "app": app.strip()[:80] if isinstance(app, str) and app.strip() else None,
                "art": _art(info),
                "position": round(position, 3) if position is not None else None,
                "duration": total if total > 0 else None,
                "duration_label": label,
                "duration_provenance": provenance,
                "paused": self._state == "PAUSED",
                "buffering": self._state == "BUFFERING",
                "rate": self._tracker.rate if self._tracker is not None else 1.0,
                "can_pause": can_pause,
                "can_seek": can_seek,
                "can_stop": True,
                "volume": volume,
                "receiver": self._receiver_label or None,
                "details": details or None,
                "rich_metadata": rich,
                "year": (rich.get("year") if rich and type(rich.get("year")) is int else receiver_year),
                "industry_links": industry_links,
                "identified": rich is not None,
                "identity_session": self.identity_session(),
            }
            if playback_state.external_is_mirroring(info):
                view["cast_elapsed"] = round(position, 3) if position is not None else None
                view["catalogue_runtime"] = self._mirror_catalogue_runtime or None
            source = self._sender.view(sender_metadata.mirror_key(self._receiver, info))
            if source is not None:
                if self._state == "PLAYING" and not source["paused"] and source.get("levels") is not None:
                    view["levels"] = source["levels"]
                # Explicitly paired sender clock, not cast elapsed or receiver seek authority.
                view["sender_identification_available"] = self._sender_catalogue_enabled()
                view["source_position_known"] = source["position"] is not None
                view["catalogue_runtime"] = None
                duration = source["duration"]
                view.update(title=source["title"] or title or None,
                            catalogue_identity=playback_state.external_title_query(
                                {"title": source["title"] or title}),
                            position=source["position"], duration=duration,
                            duration_label=(playback_state.external_length_label({"duration": duration})
                                            if duration else "Source length unknown"),
                            duration_provenance="sender", paused=source["paused"],
                            buffering=False, rate=source["rate"], can_seek=False,
                            rich_metadata=None, artwork=None, year=None, industry_links=[], identified=False)
                # Catalogue metadata may enrich a source, never its clock or transport.
                sender_key = self._sender_catalogue_key
                if (sender_key and self._sender.owns(sender_key[0])
                        and self._sender_catalogue_identity() == sender_key[1:]
                        and self._sender_catalogue_enabled() and self._sender_catalogue_record
                        and self._clock() < self._sender_catalogue_expires_at
                        and (self._sender_catalogue_memory_epoch is None
                             or self._sender_catalogue_memory_epoch == self.sender_confirmed_epoch())):
                    record = self._sender_catalogue_record
                    view.update(rich_metadata=dict(record), year=record.get("year"),
                                artwork=record.get("artwork"), identified=True,
                                catalogue_runtime=record.get("runtime"))
            manual = self._manual
            if manual is not None and manual["key"] == self._stream_key(self._receiver, info):
                query = manual["query"]
                view.update(title=manual["title"], catalogue_identity=query, identified=True,
                            manual_identified=True, manual_position_explicit=manual["explicit_position"],
                            rich_metadata=None, industry_links=[],
                            year=query[2] if query and query[0] == "film" else None)
                if manual["artwork"]:
                    view["artwork"] = manual["artwork"]
                runtime = manual["runtime"]
                if playback_state.external_is_mirroring(info):
                    view["catalogue_runtime"] = runtime
                if source is None and runtime and not (self._provenance == "receiver" and self._total > 0):
                    # The receiver's clock (cast elapsed for mirroring) plus the person's
                    # correction: an estimate that cannot see a pause in the source tab.
                    view.update(duration=runtime, position=round(self._manual_position(self._clock()), 3),
                                can_seek=False, duration_provenance="provider", buffering=False,
                                duration_label=playback_state.external_length_label({"duration": runtime})
                                + " (estimated)")
            if source is not None and not view["duration"]:
                # The catalogue supplies a labelled estimate, not a new clock.
                estimate = view.get("catalogue_runtime")
                source_position = source["position"]
                if (type(estimate) in (int, float) and math.isfinite(estimate) and estimate > 0
                        and (source_position is None or source_position <= estimate)):
                    view.update(duration=estimate, duration_catalogue_estimate=True,
                                duration_label=playback_state.external_length_label({"duration": estimate}) + " (estimated)")
            if view["catalogue_identity"] and not view["rich_metadata"] and not view["identified"]:
                import lookup_reason
                reason = (lookup_reason.LOOKUP_OFF if not self._sender_catalogue_enabled()
                          else self._sender_catalogue_reason if source is not None
                          else self._observer.absent_reason() if self._observer is not None else None)
                if reason is not None:
                    view["details_reason"] = reason
            view["needs_identity"] = self.needs_identity()
            view["identity_hint"] = _identity_hint(info) if view["needs_identity"] else None
            return view


def _identity_hint(info) -> dict | None:
    """Passive context for the identify box: the receiver's service label and length."""
    from external_media_harvest import _reported_provider
    provider = info["display_name"].strip() if _reported_provider(info) else None
    length = playback_state.external_length_label(info)
    length = length if length[:1].isdigit() else None
    return {"provider": provider, "length": length} if provider or length else None


def _stable(snapshot: dict | None) -> dict | None:
    """The snapshot without the moving playhead: a clock tick is not a change."""
    return None if snapshot is None else {k: v for k, v in snapshot.items() if k not in {"position", "cast_elapsed"}}


def _submit_background(work: Callable[[], None], *, done: Callable[[], None]) -> bool:
    """Run one bounded lookup on the shared runtime's network pool, then ``done``."""
    import task_runtime
    runtime = task_runtime.shared()
    future = runtime.submit("network", runtime.scope(deadline=60.0), lambda _scope: work(),
                            lambda _result, _error: done())
    return future is not None


class ExternalWatch:
    """The hosted room's observation loop: one task-runtime daemon, bounded cadence.

    With a receiver bound, ``port()`` is it and ``ours()`` says whether the core's own
    playback holds it (including a LOAD still preparing). With none bound (the daemon's
    default: no receiver configured) the receivers discovery found are observed
    instead, through passive observer ports from ``observer(kind, device)`` (``None``
    to skip one), at most ``MAX_OBSERVED`` of them; the receiver already showing
    external media is read first. A bounded background sweep harvests other
    receivers without changing the selected stream or acquiring playback authority. Reads go through
    each port's ``external_info`` (never launches an app). ``publish`` runs when the
    contract changed, or while external media plays so the page's position moves."""

    MAX_OBSERVED = 8

    def __init__(self, model: ExternalPlayback, port: Callable[[], object],
                 ours: Callable[[], bool], publish: Callable[[], None], *,
                 discovered: Callable[[], tuple] | None = None,
                 observer: Callable[[str, object], object] | None = None) -> None:
        self.model, self._port, self._ours, self._publish = model, port, ours, publish
        # What every observed receiver reports, from the reads made below (#8567).
        self.devices = external_devices.ExternalDevices(model._clock)
        self._bound_key = ""
        self._discovered = discovered or (lambda: ((), ()))
        self._observer = observer
        self._observers: dict[str, tuple[object, str]] = {}  # key -> (port, label)
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._follow = 0  # quick reads left after the last transport command or new media
        self._follow_interval = FOLLOW_INTERVAL
        self._scope = None
        self._harvest_cursor = 0
        self._harvest_busy = False
        self._harvest_at = -math.inf

    @staticmethod
    def _read(port) -> dict | None:
        read = getattr(port, "external_info", None)
        if read is None:
            return None
        try:
            return read()
        except Exception:  # noqa: BLE001 - one bad read must not end observation
            return None

    def _note_device(self, key: str, label: str, info: object) -> None:
        self.devices.record(key, label, info, own_content=self.model._own_content)

    def tick(self) -> bool:
        """One observation; returns whether it published."""
        before = self.model.media_key()
        changed, ours = self._observe()
        after = self.model.media_key()
        if after is not None and after != before:
            self._follow, self._follow_interval = NEW_MEDIA_READS, NEW_MEDIA_INTERVAL
        devices = self.devices.pending()
        if changed or ours or devices or self.model.playing() or self.model.app_presence() is not None:
            self._publish()
            return True
        return False

    def _observe(self) -> tuple[bool, bool]:
        port = self._port()
        ours = False
        bound = str(getattr(port, "name", "") or "") if port is not None else ""
        if bound != self._bound_key:
            self.devices.forget(self._bound_key)
            self._bound_key = bound
        if port is not None:
            if self.model.duration_cache is not None:
                observers = self._sync_observers(exclude=bound)
            else:
                self._close_observers()
                observers = {}
            ours = self._ours()
            # While our own media plays, read only a cheap cached status (Cast) to learn
            # our stream's content id; a DLNA renderer is already polled by its own poller.
            info = (None if ours and not getattr(port, "EXTERNAL_READ_IS_CACHED", False)
                    else self._read(port))
            changed = self.model.observe(bound, info, ours=ours, own=getattr(port, "own_url", ""))
            if ours:
                self.devices.forget(bound)  # our own stream is never an external device
            else:
                self._note_device(bound, "", info)  # named by the publisher
                if (castctl.player_state(info) in EXTERNAL_STATES and self.model.receiver() != bound):
                    self.devices.forget(bound)  # the model rejected it: our tail or an expired pause
            self._sweep_knowledge(observers, exclude=bound)
            return changed, ours
        return self._observe_discovered(), False

    def _observe_discovered(self) -> bool:
        observers = self._sync_observers()
        current = self.model.receiver()
        app_only = None
        for key in sorted(observers, key=lambda k: k != current):
            port, label = observers[key]
            info = self._read(port)
            self._note_device(key, label, info)
            if castctl.player_state(info) in EXTERNAL_STATES:
                changed = self.model.observe(key, info, ours=False, label=label)
                self._sweep_knowledge(observers, exclude=key)
                return changed
            if app_only is None and reported_app_presence(info, label) is not None:
                app_only = (key, info, label)
        if app_only is not None:
            key, info, label = app_only
            return self.model.observe(key, info, ours=False, label=label)
        return self.model.clear()

    def _sweep_knowledge(self, observers, *, exclude):
        """One secondary status read per active cadence, at most one in flight."""
        if self.model.duration_cache is None:
            return
        keys = sorted(key for key in observers if key != exclude)
        if not keys:
            return
        now = self.model._clock()
        with self._lock:
            if self._harvest_busy or now - self._harvest_at < ACTIVE_INTERVAL:
                return
            key = keys[self._harvest_cursor % len(keys)]
            self._harvest_cursor += 1
            self._harvest_busy, self._harvest_at = True, now
        port = observers[key][0]

        def eligible():
            bound = self._port()
            if bound is not None and str(getattr(bound, "name", "") or "") == key:
                return False
            if self.model.receiver() == key:
                return False
            with self._lock:
                return self._observers.get(key, (None, ""))[0] is port

        def work():
            if eligible():
                info = self._read(port)
                if eligible():
                    self._note_device(key, observers[key][1], info)
                    self.model.harvest(info)

        def done():
            with self._lock:
                self._harvest_busy = False

        try:
            admitted = self.model._submit(work, done=done)
        except Exception:  # noqa: BLE001 - secondary learning never blocks foreground playback
            admitted = False
        if admitted is False:
            done()

    def _sync_observers(self, *, exclude: str = "") -> dict[str, tuple[object, str]]:
        """Observer ports for the discovered receivers, created and retired as they come and go."""
        wanted: dict[str, tuple[str, object, str]] = {}
        if self._observer is not None:
            cast, renderers = self._discovered()
            for device in cast or ():
                host = getattr(device, "host", "")
                if host:
                    key = f"{host}:{getattr(device, 'port', 0) or 8009}"
                    wanted.setdefault(key, ("cast", device, getattr(device, "name", "") or host))
            for renderer in renderers or ():
                key = getattr(renderer, "key", "")
                if key:
                    wanted.setdefault(key, ("dlna", renderer, getattr(renderer, "name", "") or key))
        wanted.pop(exclude, None)
        wanted = dict(list(wanted.items())[:self.MAX_OBSERVED])
        retired = []
        with self._lock:
            for key in list(self._observers):
                if key not in wanted:
                    retired.append(self._observers.pop(key)[0])
            for key, (kind, device, label) in wanted.items():
                if key not in self._observers:
                    try:
                        port = self._observer(kind, device)
                    except Exception:  # noqa: BLE001 - one bad receiver must not stop the rest
                        port = None
                    if port is not None:
                        self._observers[key] = (port, label)
            current = dict(self._observers)
        for key in set(self.devices.keys()) - set(current) - {exclude}:
            self.devices.forget(key)
        for port in retired:
            _release(port)
        return current

    def port_for(self, receiver: str | None) -> object | None:
        """The observer port of an unbound receiver showing external media, for transport."""
        with self._lock:
            entry = self._observers.get(receiver or "")
        return entry[0] if entry is not None else None

    def _close_observers(self) -> None:
        with self._lock:
            keys = list(self._observers)
            retired, self._observers = [entry[0] for entry in self._observers.values()], {}
        for key in keys:
            self.devices.forget(key)
        for port in retired:
            _release(port)

    def poke(self) -> None:
        """Observe again soon (after a transport command), not at the idle cadence."""
        if self._follow_interval != NEW_MEDIA_INTERVAL or self._follow <= 0:
            self._follow, self._follow_interval = FOLLOW_READS, FOLLOW_INTERVAL
        self._wake.set()

    def next_interval(self) -> float:
        """Seconds to the next observation: a short burst after a command, a read just
        after a playing track's end, the active cadence while media shows, else idle."""
        if not (self.model.active() or self._ours()):
            self._follow = 0  # nothing to follow: idle polling stays cheap
            return IDLE_INTERVAL
        if self._follow > 0:
            self._follow -= 1
            return self._follow_interval
        remaining = self.model.remaining()
        if remaining is not None and 0 < remaining < ACTIVE_INTERVAL:
            return remaining + END_MARGIN
        return ACTIVE_INTERVAL

    def start(self) -> None:
        import error_log
        import task_runtime
        if self._scope is not None:
            return
        runtime = task_runtime.shared()
        scope = self._scope = runtime.scope()

        def run(active_scope) -> None:
            while not active_scope.cancelled:
                try:
                    self.tick()
                except Exception:  # noqa: BLE001 - observation must never end the daemon
                    error_log.log_throttled("external-watch",
                                            error_log.site_tag("external_watch") + "External playback observation failed",
                                            code="runtime.background_job_failed")
                if self._wake.wait(self.next_interval()):
                    self._wake.clear()
                    if active_scope.wait(COMMAND_SETTLE):  # let the receiver apply the command first
                        break
            self._close_observers()

        if runtime.spawn_daemon("external-watch", scope, run, thread_name="sc-external-watch") is None:
            scope.cancel()
            self._scope = None

    def close(self) -> None:
        scope, self._scope = self._scope, None
        if scope is not None:
            scope.cancel()
        self._wake.set()
        self._close_observers()
        self.devices.clear()


def _release(port) -> None:
    """Drop an observer without touching the receiver's playback (no STOP)."""
    close = getattr(port, "close_idle", None) or getattr(port, "close_observer", None)
    if close is None:
        return
    try:
        close()
    except Exception:  # noqa: BLE001 - cleanup of an observer is best effort
        import error_log
        error_log.log("External playback observer did not close cleanly", exc_info=True,
                      code="cast.backend_failure")
