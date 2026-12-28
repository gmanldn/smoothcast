"""What a restarted daemon may do with the TV (#9575): follow our queued YouTube video
without a LOAD, or resume a guest cast only on a TV proven free. Unsure: send nothing.

Mixins for ``ReceiverStatusMixin`` and ``ReceiverWatch``; same ``self`` contracts.
"""
from __future__ import annotations

from dataclasses import replace

import castctl
import native_youtube
import youtube_playhead


def _tv_free(info: object) -> bool:
    """A status proving nobody else is using the TV. A renderer with no apps (DLNA)
    has to say it is idle; anything unreadable is not proof. Our leftover receiver
    app may say UNKNOWN (owner decision, though that app is shared with other senders)."""
    import idle_slate  # deferred: only a restart asks
    import join_slate_policy
    if not isinstance(info, dict):
        return False
    if "app_id" in info:
        leftover = (info["app_id"] == join_slate_policy.DEFAULT_MEDIA_RECEIVER_APP_ID
                    and str(info.get("player_state") or "").upper() == "UNKNOWN"
                    and join_slate_policy.receiver_is_free(info))  # not standby, not another input
        return leftover or idle_slate.receiver_is_free(info)
    return castctl.player_state(info) == "IDLE"


class YouTubeReattachMixin:
    """Needs the owner's ``_port``, ``_lock``, ``room``, ``_send``, ``_arm`` and ``_start_status``."""

    _youtube_closed = False  # this finish/skip chain already closed the app

    def _end_youtube(self, port, unless_closed: bool = False) -> None:
        """Close the TV's YouTube app; a False answer may be asked again."""
        if unless_closed and self._youtube_closed:
            return
        end = getattr(port, "end_youtube", None)
        self._youtube_closed = end is not None and end(self._ran_out) is not False

    def reattach_youtube(self, marker: dict) -> bool:
        """After a restart, follow the queued YouTube video still on the bound TV, with no
        LOAD. False, and nothing changed, unless receiver, app, video and app session all
        match and nobody has played anything since. A video that ended meanwhile is held
        paused: nothing advances by itself, and Next works."""
        item, port, generation = marker["item"], self._port, self._load_generation
        read = getattr(port, "read_youtube", None)
        if read is None or getattr(port, "name", None) != marker["receiver"] or not self._unclaimed():
            return False
        info = read(native_youtube.video_id(item), marker["app_session"])  # outside the lock
        if info is not None and youtube_playhead.recast(marker, info):
            return False
        with self._lock:
            known = marker.get("known")
            known = known if type(known) in (int, float) and known > 0 else None
            if (info is None or port is not self._port or generation != self._load_generation
                    or not self._unclaimed() or not port.adopt_youtube(item, info, known)):
                return False
            if not self._send("claim", receiver=getattr(port, "name", ""))["ok"]:
                port.retire()
                return False
            self._load_generation += 1
            self._send("play", item=item)
            self._recall_followers(item, marker.get("next"))
            self._arm(item, port)
            if known:
                self.note_length(item, known)
            self._start_status(port)
            getattr(self._status, "seed", lambda _info: None)(info)
            self._load_dispatched = self._on_tv = True
            if info.get("player_state") not in ("PLAYING", "BUFFERING"):
                self._send("pause")
        # The restart forgot the send made after the LOAD, and it has no receipt (#9826).
        getattr(port, "disable_youtube_autoplay", lambda: None)()
        return True

    def resume_cast(self, media: str, start: float) -> bool:
        """After a restart: LOAD the saved guest cast only on a TV that a fresh read shows
        free, and never over a play made meanwhile. False: nothing was sent."""
        port, generation = self._port, self._load_generation
        read = getattr(port, "external_info", None)
        if read is None or not self._unclaimed() or not _tv_free(read()):  # read outside the lock
            return False
        with self._lock:
            if port is not self._port or generation != self._load_generation or not self._unclaimed():
                return False
            reply = self._receiver_command(port, "play", {"media": media, "start": start})
        return bool(reply.get("accepted"))

    def _recall_followers(self, item: str, followers) -> None:
        """Our video is not in the restored queue: keep Next and auto-advance going."""
        items = [entry["item"] for entry in self.room.snapshot()["queue"]["items"]]
        if item not in items and isinstance(followers, list):
            following = next((other for other in followers if other in items), None)
            if following:
                self.room.successors.note([item, following], [following])

    def _unclaimed(self) -> bool:
        state = self.room.snapshot()["playback"]
        return (not self._closing and not self._detaching and self._load_idle.is_set()
                and state["status"] == "idle" and state["owner"] is None)


SHORT_SETTLE = 15.0  # an advert's video resumes well within this


class HeldEndMixin:
    """``ReceiverWatch`` part: a finished video whose end is not yet certain."""

    def seed(self, info: dict) -> None:
        """A status already read; a video it shows as finished is held until a change."""
        self.feed(info)
        identity = native_youtube.session(info)
        with self._lock:
            if (identity and identity[0] == native_youtube.video_id(self._item)
                    and castctl.player_state(info) == "IDLE" and info.get("idle_reason") == "FINISHED"):
                self._youtube_session, self._youtube_held = identity, True

    @property
    def short_end_held(self) -> bool:
        """A status that settles a held short clip may never be pushed: keep reading."""
        return self._item is not None and self._short_since is not None

    def _up_next(self, info: dict | None, identity: tuple | None, state: str) -> bool:
        """The app moved on by itself as our video ended: the queue decides instead.
        Anything started mid-video, in another app or another app session is a person's.
        Another video needs our end to be closer still (``Playhead.ran_out``)."""
        if (info or {}).get("app_id") != native_youtube.APP:
            return False
        if identity is not None:
            mine = self._youtube_session
            if identity[1] != mine[1]:
                return False
            if identity[0] != mine[0]:  # a short clip may show no IDLE before it
                return self._head.ran_out() or self._head.played_out()
            return self._head.ended()
        if not self._head.ended():
            return False
        return state == "IDLE" and str((info or {}).get("idle_reason") or "").upper() in ("", "FINISHED", "INTERRUPTED")

    def _short_end(self, video: str, identity: tuple | None, info: dict,
                   state: str) -> tuple:
        """A finished short clip of unknown length is an advert or the whole video (#9710).
        Our video resuming says advert; another video, or idle for long enough, says the
        video. Returns whether this status was consumed, and the outcome if settled."""
        mine = self._youtube_session
        reason = str(info.get("idle_reason") or "").upper()
        same_app = info.get("app_id") == native_youtube.APP and info.get("receiver_session_id") == mine[1]
        finishing = (state == "IDLE" and identity in (None, mine) and self._head.short_clip(info)
                     and self._head.clip_over(reason))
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
            return True, replace(event, ran_out=True)
        if same_app and identity is None and state != "IDLE":
            return True, None  # still loading whatever comes next
        self._short_since = None
        return False, None
