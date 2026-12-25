"""Native YouTube LOAD on the receiver for ``CastReceiverPort``.

Split from ``cast_receiver_port`` as a mixin; same methods, same ``self`` contract.
"""
from __future__ import annotations

import functools
import math
import time

import castctl
import error_log
import native_youtube
import youtube_captions

READ_FAILURES = 4  # tries at a TV that fails to answer after a restart


class CastReceiverYouTubeMixin:
    """Native YouTube LOAD on the receiver."""

    def note_length(self, media: str, seconds: float) -> None:
        """The catalogue length of the loaded video (see ``StreamClock.note_length``)."""
        with self._lock:
            self._youtube_length = (media, seconds)
            if self._youtube_item == media:
                self.clock.note_length(seconds)

    _youtube_length: tuple[str, float] | None = None  # latest catalogue length told to us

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

    def _follow_youtube(self, info: dict | None) -> None:
        """Keep transport on our video when the TV gives it a new media session."""
        mine, now = self._youtube_session, native_youtube.session(info)
        if (mine and now and now[:2] == mine[:2]
                and (info or {}).get("player_state") in native_youtube.PLAYING | {"BUFFERING"}):
            self._youtube_session = now

    _left_youtube: tuple[str, str, str] | None = None  # held until the next LOAD lands

    def taken_over(self) -> bool:
        """After a refused LOAD: the TV left the app session our video was in."""
        left, seen = None if self._left_for_file else self._left_youtube, self._youtube_buffering
        if left is None and seen is None:
            return False
        try:
            info = self._own_backend("info")(self._device, timeout=2) or {}
        except Exception:  # noqa: BLE001 - an unreadable TV is not proof it is free
            return True
        app = info.get("app_id")
        if app is None or app != native_youtube.APP:
            return app is not None
        if seen is None:  # otherwise our video was on its way, and another one since is not ours
            return info.get("receiver_session_id") != left[1]
        return (info.get("receiver_session_id") != seen[1]
                or native_youtube.shown_video(info) not in ("", seen[0]))

    _youtube_attempt: str | None = None  # sent to the TV, not yet confirmed
    _youtube_buffering: tuple[str, str, str] | None = None  # that attempt, seen loading

    def youtube_buffering(self) -> bool:
        """A LOAD is waiting on the TV to finish buffering our video: it may be replaced."""
        return self._youtube_buffering is not None and not self._loaded.is_set()

    _youtube_sent: tuple[str, dict | None] | None = None  # (video, TV before the send)

    def stop_buffering_youtube(self) -> bool:
        """Stop before playback was confirmed: close our video, now or when it shows up
        (watched off the LOAD worker until the next LOAD). True when closed now."""
        sent = self._youtube_sent
        if sent is None:
            return False
        step = functools.partial(self._close_sent_youtube, *sent, self._youtube_buffering)
        closed = step()
        if closed is None:
            self._late.follow(lambda: step() is not None)
        return closed is True

    def _close_sent_youtube(self, video: str, before: dict | None, seen) -> bool | None:
        """One look: True closed, False no longer ours to close, None not there yet."""
        try:
            info = self._own_backend("info")(self._device, timeout=2) or {}
        except Exception:  # noqa: BLE001 - an unreadable TV is asked again
            return None
        shown = native_youtube.shown_video(info) if info.get("app_id") == native_youtube.APP else ""
        if shown and shown not in (video, native_youtube.shown_video(before or {})):
            return False  # someone else's video
        if not native_youtube.started_since(video, info, before):
            return None
        if seen is not None and native_youtube.session(info)[:2] != seen[:2]:
            return False  # our video, but not the app session it was loading in
        try:
            self._cast.quit_app()
            return True
        except Exception:  # noqa: BLE001 - an unconfirmed Stop, never a daemon crash
            error_log.log("YouTube could not be stopped while loading", exc_info=True,
                          code="cast.backend_failure")
            self.stop_unconfirmed()
            return False

    def end_youtube(self, up_next: bool = False) -> bool:
        """Nothing more will play: close the app before its up-next does. Never while it
        shows, or may be playing, a video we did not send it, unless ours had just run out
        (``up_next``): then that video is the app's autoplay."""
        session = self._youtube_session or self._left_youtube
        if session is None:
            return False
        try:
            info = self._own_backend("info")(self._device, timeout=2) or {}
            if (info.get("app_id") != native_youtube.APP
                    or info.get("receiver_session_id") != session[1]):
                return False  # another app or app session is someone else's
            shown = native_youtube.shown_video(info)
            if (not up_next and shown not in (session[0], self._youtube_attempt) if shown
                    else info.get("player_state") in native_youtube.PLAYING | {"BUFFERING"}):
                return False
            self._cast.quit_app()
            self._left_youtube = None
            return True
        except Exception:  # noqa: BLE001 - the room still goes idle
            error_log.log("YouTube could not be closed after the queue ended", exc_info=True,
                          code="cast.backend_failure")
            return False

    def _load_youtube(self, media: str, video: str, start: float, cancel) -> bool:
        # Do not feed provider identities to ffprobe/FFmpeg. The native YouTube
        # application handles playback, availability, authentication and adverts.
        try:
            device = self._connect()
            if cancel is not None and cancel.is_set():
                return False
            self._left_youtube, self._left_for_file = self._youtube_session or self._left_youtube, False
            self.retire()  # retire the local HLS generation; never STOP another app
            self._native_unconfirmed = True
            self._youtube_attempt = video
            self._youtube_buffering = self._youtube_sent = None
            reads = 0

            def read():
                nonlocal reads
                info = self._own_backend("info")(device, timeout=2)
                reads += 1
                if reads > 1 and native_youtube.loading(video, info):  # the first is the baseline
                    self._youtube_buffering = native_youtube.session(info)
                return info

            self._late.cancel()  # about to be sent: no late STOP may follow into it
            def sending(before):
                self._youtube_sent = (video, before)

            read.sending = sending  # ``launch`` says when it really sends
            info = native_youtube.launch(self._cast, video, read, cancel)
            if info is None or (cancel is not None and cancel.is_set()):
                return False
            identity = native_youtube.session(info)
            if identity is None or identity[0] != video:
                return False
            if start > 0:
                # Resume is an explicit receiver seek, not an FFmpeg offset.
                if native_youtube.session(read()) != identity:
                    return False
                if not castctl.command(device, "seek", str(start), timeout=self._transport_timeout())[0]:
                    return False
            duration = info.get("duration")
            runtime = float(duration) if type(duration) in (int, float) and math.isfinite(duration) else 0.0
            with self._lock:
                self._youtube_item, self._youtube_session = media, identity
                self._left_youtube = self._youtube_attempt = self._youtube_buffering = None
                self._youtube_sent = None
                self._native_unconfirmed = False
                self._youtube_captions = False
                self.clock.start(0.0, runtime)
                self.clock.observe(info, True)
                self.clock.native_player()  # ``runtime`` may be a pre-roll advert's
                if start > 0:
                    self.clock.transport("PLAYING", start)
            return True
        except Exception:  # noqa: BLE001 - refused native LOAD follows the normal recovery path
            error_log.log("Native YouTube playback could not be confirmed", exc_info=True,
                          code="cast.backend_failure")
            return False

    def youtube_captions(self) -> bool | None:
        """Whether captions were last sent as on; None when no YouTube video is ours."""
        return self._youtube_captions if self._youtube_session is not None else None

    def set_youtube_captions(self, wanted: bool) -> str | None:
        """Ask the TV's YouTube app to show or hide captions.

        Returns a ``youtube_captions.CAPTIONS_*`` outcome, or None when it was not asked.
        """
        session = self._youtube_session
        if session is None:
            return None
        info = self._own_backend("info")(self._device, timeout=2)
        if native_youtube.session(info) != session:
            return None  # never change a replacement video or another app
        language = ""
        if wanted:
            preferred = self._cfg.get("preferred_subtitle_languages")
            language = youtube_captions.choose_captions(session[0], preferred)
            language = language or youtube_captions.caption_language(preferred)  # no track known

        def taken() -> None:  # may run after this call returns
            if self._youtube_session == session:
                self._youtube_captions = wanted

        return youtube_captions.set_captions(self._cast, session[0], language, on_sent=taken)
