"""Native YouTube LOAD on the receiver for ``CastReceiverPort``.

Split from ``cast_receiver_port`` as a mixin; same methods, same ``self`` contract.
"""
from __future__ import annotations

import math

import castctl
import error_log
import native_youtube


class CastReceiverYouTubeMixin:
    """Native YouTube LOAD on the receiver."""

    def note_length(self, media: str, seconds: float) -> None:
        """The catalogue length of the loaded video (see ``StreamClock.note_length``)."""
        with self._lock:
            if self._youtube_item == media:
                self.clock.note_length(seconds)

    def _load_youtube(self, media: str, video: str, start: float, cancel) -> bool:
        # Do not feed provider identities to ffprobe/FFmpeg. The native YouTube
        # application handles playback, availability, authentication and adverts.
        try:
            device = self._connect()
            if cancel is not None and cancel.is_set():
                return False
            self.retire()  # retire the local HLS generation; never STOP another app
            self._native_unconfirmed = True

            def read():
                return self._own_backend("info")(device, timeout=2)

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
                self._native_unconfirmed = False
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
