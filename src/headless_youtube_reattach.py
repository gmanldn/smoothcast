"""Follow our queued YouTube video again after a restart, without a LOAD (#9575).

Mixins for ``ReceiverStatusMixin`` and ``ReceiverWatch``; same ``self`` contracts.
"""
from __future__ import annotations

import time
from dataclasses import replace

import castctl
import native_youtube
import youtube_playhead

# The app's autoplay follows an end within seconds; later, a new video is a person's.
HELD_AUTOPLAY_WINDOW = 30.0


class YouTubeReattachMixin:
    """Needs the owner's ``_port``, ``_lock``, ``room``, ``_send``, ``_arm`` and ``_start_status``."""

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
        return True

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


class HeldEndMixin:
    """``ReceiverWatch`` part: a video that had finished before we looked."""

    def seed(self, info: dict) -> None:
        """A status already read; a video it shows as finished is held until a change."""
        self.feed(info)
        identity = native_youtube.session(info)
        with self._lock:
            if (identity and identity[0] == native_youtube.video_id(self._item)
                    and castctl.player_state(info) == "IDLE" and info.get("idle_reason") == "FINISHED"):
                self._youtube_session, self._youtube_held = identity, True
                self._youtube_held_at = time.monotonic()

    def _after_held_end(self, identity: tuple | None, info: dict | None, state: str):
        import receiver_watch as rw  # deferred: it imports this module
        change = youtube_playhead.after_end(self._youtube_session, identity, info or {}, state)
        if change == "autoplay" and time.monotonic() - self._youtube_held_at <= HELD_AUTOPLAY_WINDOW:
            # that is our video ending, so the queue takes over
            event = self._idle_event({"idle_reason": "FINISHED"})
            return replace(event, ran_out=True) if event.kind == rw.FINISHED else event
        return (rw.WatchEvent(rw.LOST, self._item, "The TV moved on from the finished video.", allow_recovery=False)
                if change else None)
