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

import math
import threading
import time
from collections.abc import Callable

import cast_first_paint
import castctl
import external_duration_observation as observation
import media_knowledge
import playback_state
import sender_metadata
from config_defaults import DEFAULTS

EXTERNAL_STATES = frozenset({"PLAYING", "PAUSED", "BUFFERING"})
OWN_GRACE = 4.0          # seconds a content-less sample after our own playback stays ours
ACTIVE_INTERVAL = 1.5    # observation cadence while external media plays (DLNA poller's)
IDLE_INTERVAL = 5.0      # cadence while the receiver shows nothing external
# The bound receiver is the one this room casts to; its Cast status read is a push
# cache, so checking it at the active cadence while idle costs no receiver I/O and
# a phone's new cast reaches Live within one interval instead of five.
BOUND_IDLE_INTERVAL = ACTIVE_INTERVAL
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
# A sparse poll may retain the proven stream's end time for display; only the
# current sample's own evidence may grant seek authority.
HELD_DURATION = "_sc_retained_duration"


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
    seconds = float(value)
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def capabilities(info: dict, provenance: str) -> tuple[bool, bool]:
    """``(can_pause, can_seek)`` from receiver evidence only.

    Cast reports ``supportedMediaCommands``; without it pause is offered (as the
    desktop did) and seek needs a receiver-reported length and position. A provider
    or estimated length never makes another app's stream seekable."""
    live = str(info.get("stream_type") or "").upper() == "LIVE"
    position = _reported_seconds(info.get("current_time"))
    retained = info.get(HELD_DURATION) is True
    seekable = (provenance == "receiver" and not retained and position is not None and not live)
    commands = info.get("supported_media_commands")
    if type(commands) is int:
        return bool(commands & CMD_PAUSE), bool(commands & CMD_SEEK) and seekable
    return True, seekable


def _identity_evidence(info: dict) -> tuple:
    """Identity fields the receiver actually reported; an omitted field is no evidence.

    ``media_session_id`` is minted by the receiver, ``content_id`` is the sender's
    opaque stream identity and ``app_id`` names the sending app. Sparse status
    samples routinely omit some of them, so absence must not end continuity.
    """
    session = info.get("media_session_id")
    content = info.get("content_id")
    app = info.get("app_id")
    return (session if type(session) is int and session > 0 else None,
            content if isinstance(content, str) and content.strip() else None,
            app if isinstance(app, str) and app.strip() else None)


def _conflicting_evidence(previous: dict, current: dict) -> bool:
    """A different *known* value proves another stream; a missing one proves nothing."""
    return any(old is not None and new is not None and old != new
               for old, new in zip(_identity_evidence(previous), _identity_evidence(current)))


def _restarted_transport(previous: dict, current: dict) -> bool:
    """A proof-less sample that jumped back to the start belongs to a new stream."""
    old = playback_state._display_seconds(previous.get("current_time"))
    new = playback_state._display_seconds(current.get("current_time"))
    return old is not None and old >= 30.0 and new is not None and new <= 1.0


def _stream_type(info: dict) -> str:
    value = info.get("stream_type")
    return value.strip().upper() if isinstance(value, str) else ""


def _same_media(previous, current) -> bool:
    """The two samples describe one proven stream, judged by conflict, not by presence.

    A field the current sample omits is not a contradiction: only a different
    non-empty title, catalogue identity or transport identity ends continuity.
    Mirroring may change source tabs without changing its transport session, so
    it never inherits a previous tab's title.
    """
    if (not previous or playback_state.external_is_mirroring(previous)
            or playback_state.external_is_mirroring(current)
            or _conflicting_evidence(previous, current)):
        return False
    old_title = playback_state._sender_media_title(previous)
    new_title = playback_state._sender_media_title(current)
    old_query = playback_state.external_title_query(previous)
    new_query = playback_state.external_title_query(current)
    # A bare title in a sparse sample may be missing the prior release date.
    same_bare_film = bool(old_query and new_query and old_query[0] == "film"
                          and new_query == ("programme", old_query[1], 0, 0)
                          and old_title == new_title)
    if (new_title and new_title != old_title) or (new_query and new_query != old_query and not same_bare_film):
        return False
    old_session, old_content, old_app = _identity_evidence(previous)
    if not old_title and not old_query and old_content is None:
        return False  # nothing was proven, so there is nothing to carry
    new_session = _identity_evidence(current)[0]
    if old_session is not None and new_session is None and "media_session_id" in current:
        return False  # the receiver explicitly reports no session: not proven continuity
    if not any(_identity_evidence(current)) and not new_title and _restarted_transport(previous, current):
        return False  # a proof-less restart is a new stream, never the old title
    return True


def _continuous_metadata(previous, current):
    """Retain identity evidence across partial samples of a proven media session.

    Live time, commands and volume are never carried forward. A proven stream's
    receiver-reported length may be retained across a sparse poll that omitted
    it, so the Live screen keeps its end time instead of briefly re-resolving a
    different estimate; a new stream, a live transport or a position past the
    old end never inherits it.
    """
    if not _same_media(previous, current):
        return current
    _old_session, old_content, old_app = _identity_evidence(previous)
    old_title = playback_state._sender_media_title(previous)
    new_title = playback_state._sender_media_title(current)
    result = dict(current)
    # Carry the proven opaque identity so duration lookup, the acquisition action
    # and the next sample's conflict check all keep the same media identity.
    if result.get("content_id") is None and old_content is not None:
        result["content_id"] = old_content
    if result.get("app_id") is None and old_app is not None:
        result["app_id"] = old_app
    previous_app = previous.get("display_name")
    if result.get("display_name") is None and isinstance(previous_app, str) and previous_app.strip():
        result["display_name"] = previous_app  # the same proven app labels its own stream
    if (result.get("duration") is None and _stream_type(result) != "LIVE"):
        previous_seconds = playback_state._display_seconds(previous.get("duration"))
        position = playback_state._display_seconds(result.get("current_time"))
        if previous_seconds is not None and previous_seconds > 0 and (
                position is None or position <= previous_seconds):
            # The length still describes this proven stream's end time, but the
            # sample that omitted it cannot grant seek authority on its own.
            result["duration"] = previous_seconds
            result[HELD_DURATION] = True
    prior_meta = previous.get("media_metadata")
    next_meta = current.get("media_metadata")
    meta = dict(next_meta) if isinstance(next_meta, dict) else {}
    if isinstance(prior_meta, dict):
        for key in ("seriesTitle", "season", "episode", "seasonNumber", "episodeNumber", "images",
                    "metadataType", "releaseDate"):
            if key not in meta and key in prior_meta:
                meta[key] = prior_meta[key]
    if not new_title and old_title:
        meta["title"] = old_title
    if meta:
        result["media_metadata"] = meta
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


class ExternalPlayback:
    """Pure-ish model: samples in, contract out. Duration lookups run on ``submit``."""

    def __init__(self, *, cfg: Callable[[], dict] = dict,
                 provider: Callable[[], object] = lambda: None,
                 indexer: Callable[[], object] = lambda: None,
                 submit: Callable[..., object] | None = None,
                 on_change: Callable[[], None] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.cfg, self.provider, self.indexer = cfg, provider, indexer
        self._submit = submit or _submit_background
        self.on_change = on_change
        self._clock = clock
        self._lock = threading.RLock()
        self.duration_cache: media_knowledge.MediaKnowledge | None = None
        self._harvester = None
        self._observer: observation.Observation | None = None
        self._wrapper = None
        self._own_content: str | None = None
        self._own_until = -math.inf
        self._sender = sender_metadata.SenderMetadataBridge(self._clock)
        self._reset()

    def _reset(self) -> None:
        self._sender.revoke()
        self._info: dict | None = None
        self._receiver = ""
        self._receiver_label = ""
        self._state = ""
        self._tracker = None
        self._sample_key: tuple | None = None
        self._total, self._provenance, self._label = 0.0, "unknown", None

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
            was = self._info is not None
            self._reset()
            if self._observer is not None:
                self._observer.reset()
            return was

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
        """Which external media is showing (receiver, content, receiver session), or None."""
        with self._lock:
            if self._info is None:
                return None
            return (self._receiver, self._info.get("content_id"), self._info.get("media_session_id"))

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
        if accepted and self.on_change is not None:
            self.on_change()
        return accepted

    def revoke_sender(self) -> None:
        with self._lock:
            changed = self._sender.revoke()
        if changed and self.on_change is not None:
            self.on_change()

    def muted(self) -> bool | None:
        with self._lock:
            muted = (self._info or {}).get("volume_muted")
            return muted if isinstance(muted, bool) else None

    def observe(self, receiver: str, info: dict | None, *, ours: bool, label: str = "") -> bool:
        """Feed one sample of the bound receiver; True when the published contract changed."""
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
                return self.clear()
            content = info.get("content_id")
            content = content if isinstance(content, str) and content else None
            if (self._own_content is not None and content == self._own_content) or (
                    content is None and now < self._own_until):
                return self.clear()  # still our stream, seen after our own stop or finish
            self._own_content = None
            before = self.snapshot()
            if receiver == self._receiver:
                info = _continuous_metadata(self._info, info)
            bridge_changed = self._sender.reconcile(sender_metadata.mirror_key(receiver, info))
            if self.duration_cache is not None:
                from external_media_harvest import ExternalHarvester
                if self._harvester is None or self._harvester.store is not self.duration_cache:
                    self._harvester = ExternalHarvester(self.duration_cache, self._submit)
                self._harvester.observe(info)
            metadata, generation = self._lookup(info, receiver)
            # A pushed status cache repeats one sample until the receiver reports again:
            # keep the running display clock instead of snapping back to that sample.
            # Duration is metadata, not a new position sample. In particular a
            # late receiver length must not rewind an already advancing clock.
            identity = (info.get("app_id"), info.get("media_session_id"), content)
            if not any(identity[1:]):
                identity += (playback_state.external_title_identity(info),)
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
                    info, state, metadata, generation=generation)
            else:
                self._tracker.duration = self._total
            self._label = observation.label(
                info, self._total, self._provenance,
                catalogue_runtime=playback_state.external_mirror_catalogue_duration(info, metadata, generation))
            after = self.snapshot()
        # A paused/buffering receiver can seek from another controller. Unlike
        # playing, paused observations are not periodically pushed to the portal.
        stationary_seek = (state != "PLAYING" and before is not None
                           and after is not None and before["position"] != after["position"])
        return bridge_changed or _stable(before) != _stable(after) or stationary_seek

    def _lookup(self, info: dict, receiver: str):
        """The desktop's ``observe_window`` without a window: never blocks on a provider."""
        cfg = self.cfg() or {}
        enabled = cfg.get(observation.LOOKUP_KEY, DEFAULTS[observation.LOOKUP_KEY]) is True
        title_enabled = cfg.get(observation.TITLE_LOOKUP_KEY,
                                DEFAULTS[observation.TITLE_LOOKUP_KEY]) is True
        base = self.provider()
        local = callable(getattr(self.indexer(), "search_rows", None))
        if not ((enabled and callable(getattr(base, "youtube_duration", None)))
                or (title_enabled and callable(getattr(base, "title_duration", None))) or local
                or self.duration_cache is not None):
            if self._observer is not None:
                self._observer.reset()
            return None, None
        if self._wrapper is None or self._wrapper.base is not base:
            from library_runtime import LibraryDurationProvider
            self._wrapper = LibraryDurationProvider(base, self.indexer)
        if (self._observer is None or self._observer.provider is not self._wrapper
                or self._observer.knowledge is not self.duration_cache):
            def start(work):
                return self._submit(work, done=self._refresh)
            self._observer = observation.Observation(self._wrapper, start, knowledge=self.duration_cache)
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
            total, provenance = playback_state.external_display_duration(
                info, metadata, generation=generation)
            position = tracker.value()
            if provenance in {"provider", "estimate"} and position is not None and position > total:
                return  # a stale provider length cannot move the playhead backwards
            label = observation.label(
                info, total, provenance,
                catalogue_runtime=playback_state.external_mirror_catalogue_duration(info, metadata, generation))
            if (total, provenance, label) == (self._total, self._provenance, self._label):
                return
            tracker.duration = total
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
            position = self._tracker.value() if self._tracker is not None else None
            volume = castctl.volume_percent(info) if "volume_level" in info else None
            from portal_cover import external_art_url
            view = {
                "title": title or None,
                "acquisition": _acquisition_identity(info),
                "artwork": external_art_url(info),
                "app": app.strip()[:80] if isinstance(app, str) and app.strip() else None,
                "art": _art(info),
                "position": round(position, 3) if position is not None else None,
                "duration": self._total if self._total > 0 else None,
                "duration_label": self._label,
                "duration_provenance": self._provenance,
                "paused": self._state == "PAUSED",
                "buffering": self._state == "BUFFERING",
                "rate": self._tracker.rate if self._tracker is not None else 1.0,
                "can_pause": can_pause,
                "can_seek": can_seek,
                "can_stop": True,
                "volume": volume,
                "receiver": self._receiver_label or None,
                "details": playback_state.external_details(info, length_label=self._label) or None,
            }
            source = self._sender.view(sender_metadata.mirror_key(self._receiver, info))
            if source is not None:
                # Explicitly paired sender clock, not cast elapsed or receiver seek authority.
                duration = source["duration"]
                view.update(title=source["title"] or title or None,
                            position=source["position"], duration=duration,
                            duration_label=(playback_state.external_length_label({"duration": duration})
                                            if duration else "Source length unknown"),
                            duration_provenance="sender", paused=source["paused"],
                            buffering=False, rate=source["rate"], can_seek=False)
            return view


def _stable(snapshot: dict | None) -> dict | None:
    """The snapshot without the moving playhead: a clock tick is not a change."""
    return None if snapshot is None else {k: v for k, v in snapshot.items() if k != "position"}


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
    external media is read first and alone while it keeps playing. Reads go through
    each port's ``external_info`` (never launches an app). ``publish`` runs when the
    contract changed, or while external media plays so the page's position moves."""

    MAX_OBSERVED = 8

    def __init__(self, model: ExternalPlayback, port: Callable[[], object],
                 ours: Callable[[], bool], publish: Callable[[], None], *,
                 discovered: Callable[[], tuple] | None = None,
                 observer: Callable[[str, object], object] | None = None) -> None:
        self.model, self._port, self._ours, self._publish = model, port, ours, publish
        self._discovered = discovered or (lambda: ((), ()))
        self._observer = observer
        self._observers: dict[str, tuple[object, str]] = {}  # key -> (port, label)
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._follow = 0  # quick reads left after the last transport command or new media
        self._follow_interval = FOLLOW_INTERVAL
        self._scope = None

    @staticmethod
    def _read(port) -> dict | None:
        read = getattr(port, "external_info", None)
        if read is None:
            return None
        try:
            return read()
        except Exception:  # noqa: BLE001 - one bad read must not end observation
            return None

    def tick(self) -> bool:
        """One observation; returns whether it published."""
        before = self.model.media_key()
        changed, ours = self._observe()
        after = self.model.media_key()
        if after is not None and after != before:
            self._follow, self._follow_interval = NEW_MEDIA_READS, NEW_MEDIA_INTERVAL
        if changed or ours or self.model.playing():
            self._publish()
            return True
        return False

    def _observe(self) -> tuple[bool, bool]:
        port = self._port()
        ours = False
        if port is not None:
            self._close_observers()  # the bound receiver is observed through its own port
            ours = self._ours()
            # While our own media plays, read only a cheap cached status (Cast) to learn
            # our stream's content id; a DLNA renderer is already polled by its own poller.
            info = (None if ours and not getattr(port, "EXTERNAL_READ_IS_CACHED", False)
                    else self._read(port))
            return self.model.observe(str(getattr(port, "name", "") or ""), info, ours=ours), ours
        return self._observe_discovered(), False

    def _observe_discovered(self) -> bool:
        observers = self._sync_observers()
        current = self.model.receiver()
        for key in sorted(observers, key=lambda k: k != current):
            port, label = observers[key]
            info = self._read(port)
            if castctl.player_state(info) in EXTERNAL_STATES:
                return self.model.observe(key, info, ours=False, label=label)
        return self.model.clear()

    def _sync_observers(self) -> dict[str, tuple[object, str]]:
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
        if len(wanted) > self.MAX_OBSERVED:
            # A home with many receivers must never drop the one already showing
            # external media: keep it, then the first discovered others.
            current = self.model.receiver()
            kept = [key for key in wanted if key == current]
            kept += [key for key in wanted if key != current][:self.MAX_OBSERVED - len(kept)]
            wanted = {key: wanted[key] for key in kept}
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
            retired, self._observers = [entry[0] for entry in self._observers.values()], {}
        for port in retired:
            _release(port)

    def poke(self) -> None:
        """Observe again soon (after a transport command), not at the idle cadence."""
        if self._follow_interval != NEW_MEDIA_INTERVAL or self._follow <= 0:
            self._follow, self._follow_interval = FOLLOW_READS, FOLLOW_INTERVAL
        self._wake.set()

    def next_interval(self) -> float:
        """Seconds to the next observation: a short burst after a command, a read just
        after a playing track's end, the active cadence while media shows, else idle.

        A bound Cast receiver idles at the active cadence: its status read comes from
        the backend's push cache, so a new phone cast is picked up within 1.5 s rather
        than waiting out the cheap discovered-receiver interval.
        """
        if not (self.model.active() or self._ours()):
            self._follow = 0  # nothing to follow: idle polling stays cheap
            return BOUND_IDLE_INTERVAL if self._bound_read_is_cached() else IDLE_INTERVAL
        if self._follow > 0:
            self._follow -= 1
            return self._follow_interval
        remaining = self.model.remaining()
        if remaining is not None and 0 < remaining < ACTIVE_INTERVAL:
            return remaining + END_MARGIN
        return ACTIVE_INTERVAL

    def _bound_read_is_cached(self) -> bool:
        """The bound receiver answers observation from its push cache, not a probe."""
        try:
            port = self._port()
        except Exception:  # noqa: BLE001 - an unavailable port just means the cheap idle cadence
            return False
        return bool(getattr(port, "EXTERNAL_READ_IS_CACHED", False))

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
                    error_log.log_throttled("external-watch", "External playback observation failed",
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
