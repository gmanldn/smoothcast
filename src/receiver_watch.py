"""Receiver status watcher for the windowless owner (#3369, #2007). GTK-free.

The desktop learns that an item finished, failed or lost its receiver in
``cast_discovery._poll_done``/``cast_session._maybe_finished``, which are widget-bound.
This module re-hosts those decisions for ``HeadlessOwner`` from the engine's pure
pieces: ``castctl.player_state`` (status -> state), ``playback_state.PLAYING_STATES``
and ``playback_state.next_media`` (what plays next, as ``session_plan.finish_plan``).

``ReceiverWatch`` is pure: status in, at most one outcome per armed item out. It is
armed when a play is *accepted*, before its LOAD, because a short item can reach IDLE
before ``load()`` returns (measured against fakecast: PLAYING and IDLE/FINISHED 10 ms
apart, around ``load()``'s return). The last status seen before arming is the baseline; our
media is the first playing state that is new against it (other content, or a start
after an IDLE). Only our media can finish, fail or be cancelled, so stale status, the
previous item's INTERRUPTED and a cached replay never end the new item. Unlike the
desktop, IDLE/ERROR is a failure, not a finish, and another sender's media replacing
ours is a loss, so the owner never auto-advances over someone else's cast.

``StatusFeed`` delivers status: push when the backend has it (reads are polled only to
confirm a suspected loss, never alongside push), else a poll while armed.
"""
from __future__ import annotations

import math
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace

import castctl
import native_youtube
import youtube_playhead
import playback_state
from headless_youtube_reattach import HeldEndMixin
import settings
from receiver_status_feed import (
    CONFIRM_INTERVAL as CONFIRM_INTERVAL,
    POLL_INTERVAL as POLL_INTERVAL,
    StatusFeed as StatusFeed,
)

FINISHED, FAILED, LOST = "finished", "failed", "lost"
SHORT_SETTLE = 15.0  # an advert's video resumes well within this
MISS_LIMIT = 3          # consecutive unavailable reads before the receiver counts as lost


@dataclass(frozen=True, repr=False)
class RecoveryEvidence:
    """Private, observed HLS identity and last confirmed receiver seconds."""

    receiver_session_id: str
    media_session_id: int
    content_id: str
    elapsed: float

    def guard(self) -> dict:
        return {"receiver_session_id": self.receiver_session_id,
                "media_session_id": self.media_session_id, "content_id": self.content_id}


def _recovery_identity(info, expected):
    if not isinstance(info, dict) or not expected or info.get("content_id") != expected:
        return None
    session, media = info.get("receiver_session_id"), info.get("media_session_id")
    if (info.get("app_id") != "CC1AD845"
            or not isinstance(session, str) or not 0 < len(session) <= 128
            or type(media) is not int or media <= 0 or len(expected) > 4096):
        return None
    return session, media, expected


def _confirmed_elapsed(info):
    value = info.get("current_time")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value) if math.isfinite(value) and value >= 0 else None
    except OverflowError:
        return None


@dataclass(frozen=True)
class WatchEvent:
    kind: str  # FINISHED, FAILED or LOST
    item: str
    detail: str = ""
    generation: int | None = None
    recovery: RecoveryEvidence | None = field(default=None, repr=False)
    # Explicit relinquishment is not a transient transport failure.
    allow_recovery: bool = True
    # Our YouTube video was all but over: another one on the TV now is the app's up-next.
    ran_out: bool = False
    # Someone stopped our media at the TV itself (remote or another controller).
    stopped_at_receiver: bool = field(default=False, compare=False)
    # The TV said it is on standby or another input: nothing may wake it by itself (#9160).
    tv_away: bool = field(default=False, compare=False)


def next_item(item: str, queue: Sequence[str], cfg: dict,
              successor: str | None = None) -> str | None:
    """The desktop's finish plan for a headless queue: autonext, loop, loop_all."""
    loops = settings.PlaybackSettings.from_config(cfg)
    return playback_state.next_media(
        item, list(queue), repeat_current=loops.loop,
        auto_next=loops.auto_next,
        repeat_all=loops.loop_all, successor=successor)


class ReceiverWatch(HeldEndMixin):
    """Classify status for one armed item; reports each outcome at most once."""

    def __init__(self, on_event: Callable[[WatchEvent], None], *,
                 miss_limit: int = MISS_LIMIT) -> None:
        self._on_event = on_event
        # ``on_sample(info, active)`` sees only our stream's samples: active ones carry a
        # position, inactive ones (idle, offline, an outcome) freeze it (#3631).
        self.on_sample: Callable[[dict | None, bool], None] | None = None
        self._miss_limit = miss_limit
        self._lock = threading.Lock()
        self._feed_token: object | None = None
        self._item: str | None = None
        self._generation: int | None = None
        self._require_content = False
        self._last: tuple[str, str] | None = None  # latest (state, content), armed or not
        self._last_youtube: tuple[str, str, str] | None = None
        self._reset()

    def _reset(self) -> None:
        # The baseline is what the receiver showed *before* our LOAD; with none known,
        # any playing state is ours (the feed starts once the LOAD has connected).
        self._baseline = self._last
        self._baseline_youtube = self._last_youtube
        self._youtube_session: tuple[str, str, str] | None = None
        self._head = youtube_playhead.Playhead()
        self._youtube_advert = False  # our latest status was an advert's
        self._short_since: float | None = None  # a short clip finished: advert or our video?
        self._youtube_held = False  # it had ended before we looked (restart)
        self._youtube_replaced: set[tuple[str, str, str]] = set()
        self._idle_since_arm = (self._baseline is None
                                or self._baseline[0] not in playback_state.PLAYING_STATES)
        self._ours: str | None = None  # our media's content id, once it plays
        self._expected_content: str | None = None
        self._recovery_sample: RecoveryEvidence | None = None
        self._recovery_identity_seen = None
        self._recovery_invalidated = False
        # Only the exact, confirmed stream may establish receiver-session evidence.
        self._confirmed_receiver_app: str | None = None
        self._confirmed_receiver_session: str | None = None
        self._misses = 0
        self._standby: bool | None = None
        self._active_input: bool | None = None

    @property
    def item(self) -> str | None:
        return self._item

    @property
    def short_end_held(self) -> bool:
        """A status that settles a held short clip may never be pushed: keep reading."""
        return self._item is not None and self._short_since is not None

    def arm(self, item: str, *, generation: int | None = None,
            require_content_identity: bool = False) -> None:
        """Watch the exact LOAD generation, not just the media path."""
        with self._lock:
            self._item = item
            self._generation = generation
            self._require_content = require_content_identity
            self._reset()

    def note_length(self, item: str, seconds: float) -> None:
        """The catalogue length of the armed video: how its end is recognised."""
        with self._lock:
            if item == self._item:
                self._head.note(seconds)

    def bind_content(self, content: str, *, generation: int) -> bool:
        """Bind the actual HLS URL before LOAD; a superseded worker cannot rebind."""
        with self._lock:
            if (self._item is None or not self._require_content
                    or self._generation != generation or not content
                    or self._expected_content not in (None, content)):
                return False
            self._expected_content = content
            return True

    def disarm(self) -> None:
        """Stop watching (our own stop, release, detach): no outcome is reported."""
        with self._lock:
            self._item = None

    def bind_feed(self, token: object) -> None:
        """Admit a feed lifetime without changing the armed LOAD."""
        with self._lock:
            self._feed_token = token

    def retire_feed(self, token: object) -> None:
        """Revoke only that lifetime; a late close cannot revoke its replacement."""
        with self._lock:
            if self._feed_token is token:
                self._feed_token = None

    def feed(self, info: dict | None, *, feed_token: object | None = None) -> WatchEvent | None:
        """One status read; returns (and reports) the outcome it settled, if any."""
        with self._lock:
            if feed_token is not None and feed_token is not self._feed_token:
                return None
            armed = self._item is not None
            youtube = native_youtube.video_id(self._item)
            event = self._classify(info) if armed else None
            state = castctl.player_state(info)
            if (armed and event is None and self._require_content and self._ours
                    and isinstance(info, dict) and info.get("content_id") == self._ours
                    and state in playback_state.PLAYING_STATES):
                app, session = info.get("app_id"), info.get("receiver_session_id")
                if self._confirmed_receiver_app is None and isinstance(app, str) and app:
                    self._confirmed_receiver_app = app
                if (self._confirmed_receiver_session is None and isinstance(session, str)
                        and 0 < len(session) <= 128):
                    self._confirmed_receiver_session = session
            evidence = self._observe_recovery(info, state, event) if armed else None
            if event is not None:
                event = replace(event, generation=self._generation, recovery=evidence)
                self._item = None
                self._recovery_sample = None
            if state not in ("OFFLINE", "UNKNOWN"):
                self._last = (state, str((info or {}).get("content_id") or ""))
                self._last_youtube = native_youtube.session(info)
            content = str((info or {}).get("content_id") or "")
            # Any outcome freezes our clock; otherwise only our own content counts.
            ours = armed and self._ours is not None and (event is not None or (
                state != "UNKNOWN" and (not content or not self._ours or content == self._ours)))
            if youtube is not None:
                ours = armed and self._youtube_session is not None and not self._youtube_held and (
                    event is not None or native_youtube.session(info) == self._youtube_session)
            active = ours and event is None and state in ("PLAYING", "PAUSED", "BUFFERING")
            # Sparse active status is not evidence of this exact LOAD's clock.
            # Keep inactive/terminal samples so the established clock can freeze.
            if (ours and self.on_sample is not None
                    and (not active or not self._require_content or content == self._ours)):
                self.on_sample(info, active)
        if event is not None:
            self._on_event(event)
        return event

    def _observe_recovery(self, info, state, event):
        """Only an exact confirmed stream can supply an unattended recovery guard."""
        if not self._require_content or self._recovery_invalidated:
            return None
        identity = _recovery_identity(info, self._expected_content)
        if identity is not None and self._recovery_identity_seen not in (None, identity):
            self._recovery_invalidated = True
            self._recovery_sample = None
            return None
        if event is not None:
            sample = self._recovery_sample
            if (event.kind == FAILED and state == "IDLE" and identity is not None
                    and identity == self._recovery_identity_seen and sample is not None
                    and info.get("idle_reason") == "ERROR"
                    and info.get("is_stand_by") is False and info.get("is_active_input") is True):
                return sample
            return None
        if identity is None or state not in {"PLAYING", "PAUSED", "BUFFERING"}:
            self._recovery_sample = None
            return None
        self._recovery_identity_seen = identity
        if state in {"PLAYING", "PAUSED"}:
            elapsed = _confirmed_elapsed(info)
            self._recovery_sample = RecoveryEvidence(*identity, elapsed) if elapsed is not None else None
        return None

    def _classify(self, info: dict | None) -> WatchEvent | None:
        item = self._item
        state = castctl.player_state(info)
        # Sparse media updates must not erase a reported TV input/power change.
        if isinstance(info, dict):
            if type(info.get("is_stand_by")) is bool:
                self._standby = info["is_stand_by"]
            if type(info.get("is_active_input")) is bool:
                self._active_input = info["is_active_input"]
        if self._require_content and self._expected_content is None:
            return None  # preparing, not yet authorised to attribute receiver outcomes
        if state == "OFFLINE":
            if self._require_content and self._ours is None:
                return None  # the LOAD confirmation owns initial connection failure
            self._misses += 1
            return (WatchEvent(LOST, item, "The receiver stopped answering.")
                    if self._misses >= self._miss_limit else None)
        youtube = native_youtube.video_id(item)
        if youtube is not None:
            self._misses = 0
            return self._classify_youtube(youtube, info, state)
        if state == "UNKNOWN":
            # The backend deliberately omits cached media on an app/session
            # replacement. Explicit receiver identity loss is not merely a
            # sparse media update, but only after our exact LOAD was confirmed.
            if self._require_content and self._ours and isinstance(info, dict):
                app, session = info.get("app_id"), info.get("receiver_session_id")
                app_changed = (self._confirmed_receiver_app is not None
                               and isinstance(app, str) and app != self._confirmed_receiver_app)
                session_changed = (self._confirmed_receiver_session is not None
                                   and isinstance(session, str) and 0 < len(session) <= 128
                                   and session != self._confirmed_receiver_session)
                if app_changed or session_changed:
                    return WatchEvent(LOST, item, "The receiver app or session changed.", allow_recovery=False)
            return None  # an otherwise partial payload proves neither life nor an outcome
        self._misses = 0
        content = str((info or {}).get("content_id") or "")
        if self._ours is None:
            if self._require_content:
                if content == self._expected_content and state in playback_state.PLAYING_STATES:
                    self._ours = content
            elif state == "IDLE":
                self._idle_since_arm = True
            elif self._idle_since_arm or content != self._baseline[1]:
                self._ours = content  # legacy receiver without a generated content identity
            return None
        if content and self._ours and content != self._ours:
            if self._require_content and state == "IDLE":
                return None  # completion of a different URL cannot retire our stream
            return WatchEvent(LOST, item, "Another app took over the receiver.", allow_recovery=False)
        if state != "IDLE":
            return None
        return self._idle_event(info)

    def _classify_youtube(self, video: str, info: dict | None, state: str) -> WatchEvent | None:
        identity = native_youtube.session(info)
        item = self._item
        if self._youtube_held:
            # When it ended is unknown, so the app's up-next looks like a person's pick.
            return (WatchEvent(LOST, item, "The TV moved on from the finished video.", allow_recovery=False)
                    if youtube_playhead.moved_on(self._youtube_session, identity, info or {}, state) else None)
        if self._youtube_session is None:
            if state == "IDLE":
                self._idle_since_arm = True
            if (identity is not None and identity[0] == video and state in native_youtube.PLAYING
                    and (identity != self._baseline_youtube or self._idle_since_arm)):
                self._youtube_session = identity
                self._observe_youtube(info)
            return None
        held, event = self._short_end(video, identity, info or {}, state)
        if held:
            return event
        if self._renewed(identity, info, state):
            self._youtube_replaced.add(self._youtube_session)
            self._youtube_session = identity
        if identity != self._youtube_session:
            if identity is not None and (identity == self._baseline_youtube or identity in self._youtube_replaced):
                return None  # a late redelivery of an earlier media session
            if self._up_next(info, identity, state):
                return self._idle_event({"idle_reason": "FINISHED"})
            if state == "IDLE" or identity is not None or (info or {}).get("app_id") not in (None, native_youtube.APP):
                return WatchEvent(LOST, item, "YouTube playback ownership or completion was not confirmed.", allow_recovery=False)
            return None  # incomplete app/ad status never advances the room queue
        if state != "IDLE":
            self._observe_youtube(info)
            return None
        reason = str((info or {}).get("idle_reason") or "").upper()
        if reason in ("", "FINISHED", "INTERRUPTED") and self._head.short_clip(info or {}):
            return None  # possibly an advert: never advance on it
        if reason in ("", "FINISHED", "INTERRUPTED") and not self._head.ended():
            if self._head.advert(info or {}):
                return None  # an advert finished, not our video
        elif reason in ("", "INTERRUPTED"):
            return self._idle_event({"idle_reason": "FINISHED"})
        return self._idle_event(info)

    def _short_end(self, video: str, identity: tuple | None, info: dict,
                   state: str) -> tuple[bool, WatchEvent | None]:
        """A finished short clip of unknown length is an advert or the whole video (#9710).
        Our video resuming says advert; another video, or idle for long enough, says the
        video. Returns whether this status was consumed, and the outcome if settled."""
        mine = self._youtube_session
        reason = str(info.get("idle_reason") or "").upper()
        same_app = info.get("app_id") == native_youtube.APP and info.get("receiver_session_id") == mine[1]
        finishing = (state == "IDLE" and reason == "FINISHED" and identity in (None, mine)
                     and self._head.short_clip(info))
        if self._short_since is None:
            if not (finishing and same_app):
                return False, None
            self._short_since = self._head.clock()
            return True, None
        other = identity is not None and identity[0] != video and identity[1] == mine[1]
        idle = same_app and state == "IDLE" and reason in ("", "FINISHED", "INTERRUPTED") and (
            identity is None or identity == mine)
        if idle and self._head.clock() - self._short_since < SHORT_SETTLE:
            return True, None
        if other or idle:
            event = self._idle_event({"idle_reason": "FINISHED"})
            return True, replace(event, ran_out=True) if event.kind == FINISHED else event
        if same_app and identity is None and state != "IDLE":
            return True, None  # still loading whatever comes next
        self._short_since = None
        return False, None

    def _observe_youtube(self, info: dict | None) -> None:
        self._youtube_advert = self._head.advert(info or {})
        self._head.observe(info or {})

    def _renewed(self, identity: tuple | None, info: dict | None, state: str) -> bool:
        """An advert in our video can end in a new media session for it (#9465).
        Without an advert, or past the end, a new session is someone else's choice."""
        mine = self._youtube_session
        return bool(identity and mine and identity != mine and identity[:2] == mine[:2]
                    and state in ("PLAYING", "PAUSED", "BUFFERING") and identity not in self._youtube_replaced
                    and (self._youtube_advert or self._head.advert(info or {})
                         or self._head.short_clip({}))  # the clip before this session
                    and not self._head.ended())

    def _up_next(self, info: dict | None, identity: tuple | None, state: str) -> bool:
        """The app moved on by itself as our video ended: the queue decides instead.
        Anything started mid-video, in another app or another app session is a person's.
        Another video needs our end to be closer still (``Playhead.ran_out``)."""
        if (info or {}).get("app_id") != native_youtube.APP or not self._head.ended():
            return False
        if identity is not None:
            mine = self._youtube_session
            return identity[1] == mine[1] and (identity[0] == mine[0] or self._head.ran_out())
        return state == "IDLE" and str((info or {}).get("idle_reason") or "").upper() in ("", "FINISHED", "INTERRUPTED")

    def _idle_event(self, info: dict | None) -> WatchEvent | None:
        item = self._item
        reason = str((info or {}).get("idle_reason") or "").upper()
        if reason == "ERROR":
            code = (info or {}).get("error_code")
            return WatchEvent(FAILED, item, "The receiver stopped the media"
                              + (f" (error {code})." if code else "."),
                              tv_away=self._standby is True or self._active_input is False)
        if reason in ("CANCELLED", "INTERRUPTED"):
            # INTERRUPTED is another LOAD taking over; standby or another input is not a Stop.
            return WatchEvent(LOST, item, "Playback was stopped on the receiver.", allow_recovery=False,
                              stopped_at_receiver=(reason == "CANCELLED" and self._standby is not True
                                                   and self._active_input is not False))
        if reason != "FINISHED":
            return WatchEvent(LOST, item, "Receiver completion was not confirmed.", allow_recovery=False)
        if self._standby is True or self._active_input is False:
            return WatchEvent(LOST, item, "TV is on standby or another input; automatic playback stopped.", allow_recovery=False)
        return WatchEvent(FINISHED, item, ran_out=self._head.ran_out())


class ReceiverStatus:
    """What ``HeadlessOwner`` drives: one watch plus its feed, started on first connect."""

    def __init__(self, on_event: Callable[[WatchEvent], None], **feed_options) -> None:
        self.watch = ReceiverWatch(on_event)
        self._feed_options = feed_options
        self._feed: StatusFeed | None = None
        self._device: str | None = None
        self._lock = threading.Lock()

    def arm(self, item: str, *, generation: int | None = None,
            require_content_identity: bool = False) -> None:
        self.watch.arm(item, generation=generation,
                       require_content_identity=require_content_identity)

    def bind_content(self, content: str, *, generation: int) -> bool:
        return self.watch.bind_content(content, generation=generation)

    def observe_samples(self, on_sample: Callable[[dict | None, bool], None]) -> None:
        """Route our stream's status samples (``ReceiverWatch.on_sample``)."""
        self.watch.on_sample = on_sample

    def note_length(self, item: str, seconds: float) -> None:
        self.watch.note_length(item, seconds)

    def disarm(self) -> None:
        self.watch.disarm()

    def seed(self, info: dict) -> None:
        """A status already read: a push feed may stay silent until something changes."""
        self.watch.seed(info)

    def start(self, device: str) -> None:
        """Subscribe once the receiver is connected and before the LOAD goes out, so the
        first item's status (and a fast finish) is seen."""
        with self._lock:
            if self._feed is None:
                self._device = device
                self._feed = StatusFeed(self.watch, **self._feed_options)
                self._feed.start(device)

    def healthy(self) -> bool:
        """True unless a started feed's loop has died (an unstarted status has nothing to lose)."""
        with self._lock:
            return self._feed is None or self._feed.alive()

    def stop_feed(self) -> None:
        """Close the feed only: the armed item survives so a restart resumes watching it."""
        with self._lock:
            feed, self._feed = self._feed, None
        if feed is not None:
            feed.close()

    def restart(self) -> None:
        """Replace a dead feed with a fresh one on the same receiver; the armed item stays."""
        self.stop_feed()
        if self._device is not None:
            self.start(self._device)

    def close(self) -> None:
        self.watch.disarm()
        with self._lock:
            feed, self._feed = self._feed, None
        if feed is not None:
            feed.close()
