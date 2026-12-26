"""Where our own YouTube video has got to (#9372, #9589)."""
from __future__ import annotations

import time

import native_youtube

END_WINDOW = 10.0  # within this of its end, an idle or restarted video has finished
# Another video this close to our end is the app's up-next; earlier it is a person's pick.
PICK_WINDOW = 5.0
SLACK = 3.0
PLAYED_OUT = 1.0  # with no IDLE to say so, a short clip must be this close to its end
RECAST_BACK = 30.0  # this far behind our last place is a fresh start
# Without a catalogue length, a clip this short is taken for an advert: unskippable
# ones run 30 s at most, and advancing on one would cut off the video behind it.
ADVERT_CEILING = 60.0
# A TV length this close to the catalogue's is the video itself, listed a little off.
LENGTH_DRIFT = 0.15


def _seconds(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 1e9:
        return None
    return float(value)


def recast(marker: dict, info: dict) -> bool:
    """After a restart: a new media session showing our whole video well before where
    we left it was started by someone else (an advert has its own length)."""
    known, was = _seconds(marker.get("known")), _seconds(marker.get("position"))
    length, now = _seconds(info.get("duration")), _seconds(info.get("current_time"))
    return bool(str(info.get("media_session_id")) != marker.get("media_session")
                and None not in (known, was, length, now)
                and abs(length - known) <= SLACK and now < was - RECAST_BACK)


def moved_on(mine: tuple, identity: tuple | None, info: dict, state: str) -> bool:
    """Whether a status shows anything but the finished video we hold. A status naming
    no video, in the same app session, proves no change."""
    same_app = (info.get("app_id") in (None, native_youtube.APP)
                and info.get("receiver_session_id") in (None, mine[1]))
    return not (same_app and (identity is None or (identity == mine and state in ("IDLE", "UNKNOWN"))))


class Playhead:
    """Where our own video has got to, to tell the app's up-next from a person's pick.

    The app reports an advert under the video's own id with the advert's length, so
    the video has ended only at the end of a length credibly its own: one close to
    the catalogue's, or with no catalogue length one longer than an advert."""

    def __init__(self, clock=time.monotonic) -> None:
        self.clock = clock
        self.known = self.length = self.clip = self.position = self._seen = None
        self._at, self._playing, self._paused = 0.0, False, False
        self._rate = 1.0

    def note(self, seconds: float) -> None:
        self.known = _seconds(seconds) or self.known

    def _now_at(self) -> float | None:
        if self.position is None or not self._playing:
            return self.position
        return self.position + max(0.0, self.clock() - self._at) * self._rate

    def _own(self, length: float) -> bool:
        if not self.known:
            return length > ADVERT_CEILING
        drift = abs(length - self.known)
        return drift <= SLACK or (length > ADVERT_CEILING and drift <= self.known * LENGTH_DRIFT)

    def short_clip(self, info: dict) -> bool:
        """No catalogue length, and too short to tell from an advert."""
        length = _seconds(info.get("duration")) or self.clip
        return bool(not self.known and length and length <= ADVERT_CEILING)

    def clip_over(self, reason: str) -> bool:
        """An idle short clip ended: the app said so, or named no reason (or
        INTERRUPTED) with the clip played out. Mid-clip, those are someone's action."""
        if reason == "FINISHED":
            return True
        self.position, self._playing = self._now_at(), False  # idle: it moves no further
        return bool(reason in ("", "INTERRUPTED") and self.clip and self.position is not None
                    and self.position >= self.clip - SLACK)

    def advert(self, info: dict) -> bool:
        """This status's length is not the video's."""
        length, position = _seconds(info.get("duration")) or None, _seconds(info.get("current_time"))
        if length is None or (position is not None and position > length + SLACK):
            return False  # no length, or one that playback has already passed
        if self.known:
            return not self._own(length)
        reached = self._now_at()  # without a catalogue length only a mid-roll is certain
        return bool(self.length and length < self.length - SLACK
                    and reached is not None and reached > length + SLACK)

    def observe(self, info: dict) -> None:
        position, state = _seconds(info.get("current_time")), info.get("player_state")
        stamp = info.get("status_stamp")
        if stamp is not None:  # a redelivered status says nothing new
            if (stamp, position, state) == self._seen:
                return
            self._seen = (stamp, position, state)
        reached = self._now_at()
        self.clip = _seconds(info.get("duration")) or self.clip
        if self.advert(info):
            self.position, self._playing = reached, False  # the video is waiting
            return
        self.length = _seconds(info.get("duration")) or self.length
        if position is None or (state == "BUFFERING" and reached is not None and position < reached):
            position = reached  # a buffering app briefly reports zero
        self.position = position
        self._at, self._playing = self.clock(), state == "PLAYING"
        self._paused = state == "PAUSED"
        rate = info.get("playback_rate")  # the viewer's speed; odd values read as normal
        self._rate = float(rate) if type(rate) in (int, float) and 0.05 <= rate <= 4 else 1.0

    def played_out(self) -> bool:
        """A short clip of unknown length has just run out. A mid-roll advert's
        length is not ``length``, a clip left paused has not run out, and one seen
        well past its end was not being followed."""
        reached = self._now_at()
        return bool(self.short_clip({}) and self.length == self.clip and not self._paused
                    and reached is not None and -PLAYED_OUT <= reached - self.clip <= SLACK)

    def ran_out(self) -> bool:
        """Another video now can be the app's up-next: ours was all but over, and was
        not left paused short of its end."""
        return self.ended(PICK_WINDOW) and (not self._paused or self.ended(SLACK))

    def ended(self, within: float = END_WINDOW) -> bool:
        reached = self._now_at()
        # The TV's own length beats a catalogue that is a little off or missing.
        end = self.length if self.length and self._own(self.length) else self.known
        return bool(end and reached is not None and reached >= end - within)
