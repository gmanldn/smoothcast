"""Taking a native YouTube video back after a restart, for ``CastReceiverPort``.

Split from ``cast_receiver_youtube`` as a mixin; same methods, same ``self`` contract.
"""
from __future__ import annotations

import math
import time

import error_log
import native_youtube
import youtube_captions

READ_FAILURES = 4  # tries at a TV that fails to answer after a restart


class CastReceiverYouTubeReattachMixin:
    """Recognise, adopt and re-arm the YouTube video that is ours."""

    def youtube_evidence(self, media: str) -> dict | None:
        """What a restarted daemon needs to recognise this video again; cached, no I/O."""
        with self._lock:
            session = self._youtube_session
            if session is None or self._youtube_item != media:
                return None
            known = self._youtube_length
            return {"receiver": self.name, "app_session": session[1], "media_session": session[2], "position": self.position(),
                    "known": known[1] if known and known[0] == media else None,
                    "length": self.clock.duration()}

    def read_youtube(self, video: str, app_session: str, *, wait=time.sleep) -> dict | None:
        """Status only, after a restart: what the TV says when it still runs our ``video``
        in our app session, playing or finished, else None (stopped or replaced there
        too). A failed read is retried. Never launches, loads or commands anything."""
        if self._reservation is not None:
            return None
        device, failures = None, 0
        for _attempt in range(20):  # a new connection learns the media status late
            try:
                device = device or self._attach()
                info = self._own_backend("info")(device, timeout=2) or {}
            except Exception:  # noqa: BLE001 - an unreadable TV is left alone
                failures += 1
                if failures >= READ_FAILURES:
                    error_log.log("YouTube could not be read back after a restart", exc_info=True,
                                  code="cast.backend_failure")
                    return None
                wait(1.0)
                continue
            current = native_youtube.session(info)
            if current is not None:
                if current[:2] != (video, app_session):
                    return None
                state = info.get("player_state")
                if state in native_youtube.PLAYING | {"BUFFERING"}:
                    return dict(info)
                if state == "IDLE":  # cancelled or interrupted is someone's choice
                    return dict(info) if info.get("idle_reason") == "FINISHED" else None
            elif info.get("app_id") not in (None, native_youtube.APP):
                return None
            wait(0.25)
        return None

    def adopt_youtube(self, media: str, info: dict, known: float | None) -> bool:
        """Take transport of the video ``read_youtube`` confirmed. Sends nothing."""
        identity = native_youtube.session(info)
        if identity is None:
            return False
        try:  # no retry: already attached by the read, and the owner holds its lock
            self._connect()
        except Exception:  # noqa: BLE001 - not adopted; the TV plays on
            error_log.log("YouTube could not be adopted after a restart", exc_info=True,
                          code="cast.backend_failure")
            return False
        duration = info.get("duration")
        runtime = float(duration) if type(duration) in (int, float) and math.isfinite(duration) else 0.0
        with self._lock:
            self._youtube_item, self._youtube_session = media, identity
            self._youtube_captions = self._native_unconfirmed = False
            self.clock.start(0.0, runtime)
            self.clock.observe(info, info.get("player_state") in native_youtube.PLAYING | {"BUFFERING"})
            self.clock.native_player()
        if known:
            self.note_length(media, known)
        return True

    def disable_youtube_autoplay(self) -> None:
        """Ask again, without a LOAD, for the video that is ours."""
        if self._youtube_session is not None:
            youtube_captions.disable_autoplay(self._cast)
