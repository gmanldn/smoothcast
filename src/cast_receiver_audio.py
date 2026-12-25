"""Receiver volume, mute and audio-state reads for ``CastReceiverPort``.

Split from ``cast_receiver_port`` as a mixin; same methods, same ``self`` contract.
"""
from __future__ import annotations

import math

import castctl


class CastReceiverAudioMixin:
    """Receiver volume, mute and audio-state reads."""

    def set_volume(self, level: float) -> bool:
        """``level`` is the local API's 0..1; castctl and its backends take a whole percent."""
        if not math.isfinite(level):  # never send a guessed level
            return False
        percent = max(0, min(100, round(level * 100)))
        ok = self._command("volume", str(percent))
        if ok:
            self._audio = {**self._audio, "volume": percent}  # the receiver acknowledged it
        return ok

    def set_muted(self, muted: bool) -> bool:
        ok = self._command("volumemute", "true" if muted else "false")
        if ok:
            self._audio = {**self._audio, "muted": bool(muted)}
        return ok

    def has_volume_control(self) -> bool:
        return True  # every Cast receiver takes SET_VOLUME

    def _note_audio(self, info: dict | None) -> None:
        if not info:
            return
        volume = castctl.volume_percent(info)
        muted = castctl.volume_muted(info) if "volume_muted" in info else None
        self._audio = {"volume": volume if volume is not None else self._audio["volume"],
                       "muted": muted if muted is not None else self._audio["muted"]}

    def audio(self) -> dict:
        """Cached volume (whole percent) and mute; no receiver I/O."""
        return dict(self._audio)

    def refresh_audio(self) -> dict:
        """One bounded receiver read, then the cache (a toggle must not guess)."""
        if self._device and self._loaded.wait(self._settle_timeout()):
            try:
                read = castctl.info if self._routing_bound else self._own_backend("info")  # #9539
                self._note_audio(read(self._device, timeout=2))
            except Exception:  # noqa: BLE001 - an audio probe must not raise into the portal
                pass
        return self.audio()
