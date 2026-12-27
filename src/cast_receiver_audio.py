"""Receiver volume, mute and audio-state reads for ``CastReceiverPort``.

Split from ``cast_receiver_port`` as a mixin; same methods, same ``self`` contract.
"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import castctl
import loudness
import settings
import streamer


def encoder_sound(cfg: dict, audio_only: bool) -> tuple:
    """What these settings make the encoder do. Saved values it ignores change nothing here."""
    audio = settings.AudioSettings.from_config(cfg)
    return (tuple(streamer.audio_filters(cfg["audio"], audio.gain, audio.loudness,
                                         streamer.dialogue_preset(audio))),
            tuple(streamer.eq_filters(audio)), tuple(streamer.master_strip_filters(audio)),
            bool(audio_only and audio.music_autogain and audio.loudness == loudness.DEFAULT))


class CastReceiverAudioMixin:
    """Receiver volume, mute and audio-state reads."""

    _sound_loaded: tuple[str, bool, tuple] | None = None  # what the latest encoder was given

    if TYPE_CHECKING:  # the port's own state
        _session: Any
        _cfg: dict
        _audio_settings: Any
        _device: str
        _own_backend: Any

    def _remember_sound(self, media: str, info, cfg: dict) -> None:
        audio_only = getattr(info, "is_audio_only", False) is True
        try:
            self._sound_loaded = (media, audio_only, encoder_sound(cfg, audio_only))
        except Exception:  # noqa: BLE001 - live updates must never refuse a cast
            self._sound_loaded = None

    def audio_stale(self, media: str, provider=None) -> bool:
        """Whether the current settings would sound different from this cast. No I/O."""
        loaded: Any = self._sound_loaded
        if loaded is None or loaded[0] != media or self._session is None:
            return False
        read = provider or self._audio_settings
        try:
            cfg = {**self._cfg, **(read() if read is not None else {})}
            return encoder_sound(cfg, loaded[1]) != loaded[2]
        except Exception:  # noqa: BLE001 - unreadable settings never restart a cast
            return False

    def live_state(self, media: str) -> str | None:
        """A fresh TV read before an unasked restart. "PLAYING" or "PAUSED" while the TV is
        on our stream, "" when it has left it, None when that cannot be told."""
        url = getattr(getattr(self._session, "state", None), "stream_url", None)
        if not url:
            return None
        try:
            info = self._own_backend("info")(self._device, timeout=2)
        except Exception:  # noqa: BLE001 - an unreadable TV is left alone
            return None
        if not info:
            return None
        content, state = info.get("content_id"), castctl.player_state(info)
        if (content and content != url) or state == "IDLE":
            return ""
        return state if content and state in ("PLAYING", "PAUSED") else None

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

    def fresh_volume(self) -> int | None:
        """Whole percent read from the receiver now, or None; never the cache."""
        if not (self._device and self._loaded.wait(self._settle_timeout())):
            return None
        try:
            read = castctl.info if self._routing_bound else self._own_backend("info")  # #9539
            info = read(self._device, timeout=2)
            self._note_audio(info)
            return castctl.volume_percent(info)
        except Exception:  # noqa: BLE001 - unreadable is unknown
            return None

    def refresh_audio(self) -> dict:
        """One bounded receiver read, then the cache (a toggle must not guess)."""
        if self._device and self._loaded.wait(self._settle_timeout()):
            try:
                read = castctl.info if self._routing_bound else self._own_backend("info")  # #9539
                self._note_audio(read(self._device, timeout=2))
            except Exception:  # noqa: BLE001 - an audio probe must not raise into the portal
                pass
        return self.audio()
