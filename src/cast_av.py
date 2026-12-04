#!/usr/bin/env python3
"""Volume, track/picture choice and subtitle resolution (GTK-free)."""
from __future__ import annotations

import pathlib

import castctl
import command_trace
import dlna
import settings
import streamer
import subtitle_search

from ui_async import Async


class AvController:
    """Composition replacement for AvMixin (#691); all state stays on the host."""

    def __init__(self, window) -> None:
        self.w = window

    def _apply_volume_icon(self) -> None:
        w = self.w
        if w.mute_button.get_active():
            name = "audio-volume-muted-symbolic"
        else:
            value = w.volume_scale.get_value()
            if value < 1:
                name = "audio-volume-muted-symbolic"
            elif value < 34:
                name = "audio-volume-low-symbolic"
            elif value < 67:
                name = "audio-volume-medium-symbolic"
            else:
                name = "audio-volume-high-symbolic"
        w.mute_button.set_icon_name(name)


    def _commit_volume(self) -> bool:
        w = self.w
        w._volume_job = None
        # Debouncing must not reinterpret a change intended for TV A
        # as a fresh command to TV B after switching the selected device.
        target, w._volume_target = w._volume_target, None
        if w.device_state == "OFFLINE" or target is None or target != w._device():
            w._reject_volume()
            return False
        value = int(w.volume_scale.get_value())
        device = target
        renderer = w._dlna_renderer(device)
        if not w._volume_control_available():
            w._reject_volume("This DLNA receiver does not provide volume control")
            return False

        def current() -> bool:
            return not w._closing and device == w._device()

        def confirmed(_result=None) -> None:
            if current() and int(w.volume_scale.get_value()) == value:
                w.toast(f"Volume {value}%")

        if renderer is not None:
            Async.run(lambda: dlna.volume(renderer, value),
                      done=confirmed,
                      failed=lambda msg: w._reject_volume(f"DLNA volume: {msg}"),
                      valid=current, domain="transport")
        else:
            def done(result):
                if not current():
                    return
                ok, message = result
                if not ok:
                    w._reject_volume(message or "Volume change rejected")
                else:
                    confirmed()

            Async.run(lambda: castctl.volume(device, value),
                      done=done,
                      failed=lambda msg: w._reject_volume(f"Volume: {msg}"),
                      valid=current, domain="transport")
        return False


    def _reject_volume(self, message: str | None = None) -> None:
        """Undo an optimistic volume display the receiver never applied."""
        w = self.w
        if message:
            w.toast(message, error=True)
        known = castctl.volume_percent(w.device_info)
        if known is not None:
            w._syncing = True
            try:
                w.volume_scale.set_value(known)
            finally:
                w._syncing = False
        # Let the next poll resync the control with the receiver again.
        w._volume_user_ts = 0.0
        w._poll_device()


    def _nudge_volume(self, delta: int) -> None:
        w = self.w
        if not w._volume_control_available():
            w.toast("This DLNA receiver does not provide volume control", error=True)
            return
        w.volume_scale.set_value(max(0, min(100, w.volume_scale.get_value() + delta)))


    def _on_mute(self, button) -> None:
        w = self.w
        if w._syncing:
            return
        muted = button.get_active()
        w._apply_volume_icon()
        if w.device_state == "OFFLINE":
            return
        if not w._volume_control_available():
            w._syncing = True
            button.set_active(castctl.volume_muted(w.device_info))
            w._syncing = False
            w._apply_volume_icon()
            w.toast("This DLNA receiver does not provide mute control", error=True)
            return
        device = w._device()
        renderer = w._dlna_renderer(device)
        if renderer is not None:
            Async.run(lambda: dlna.set_muted(renderer, muted),
                      failed=lambda msg: w.toast(f"DLNA mute: {msg}", error=True), domain="transport")
        else:
            Async.run(lambda: castctl.set_muted(device, muted), domain="transport",
                      failed=lambda msg: w.toast(f"Mute failed: {msg}", error=True))
        w.toast("Muted" if muted else "Sound on")


    @command_trace.traced("desktop", "mute")
    def toggle_mute(self) -> None:
        w = self.w
    def _apply_audio_track_choice(self, choice: int) -> bool:
        """Apply a web-selected stream index to the exact active local session."""
        import av_track_choice
        return av_track_choice.apply_audio_track_choice(self.w, choice)


    def _apply_subtitle_track_choice(self, choice: int) -> bool:
        """Apply a web-selected embedded subtitle index to the exact active local session."""
        import av_track_choice
        return av_track_choice.apply_subtitle_track_choice(self.w, choice)


    def _apply_picture_choice(self, key: str, value) -> bool:
        """Apply a web-selected colour adjustment to the exact active local session."""
        import av_picture_choice
        return av_picture_choice.apply_picture_choice(self.w, key, value)


    def _resolve_subs(self, video: pathlib.Path, *, config: dict | None = None) -> pathlib.Path | None:
        w = self.w
        cfg = w.cfg if config is None else config
        mode = cfg["subs"]
        if mode == "off":
            return None
        if mode == "pick":
            path = pathlib.Path(cfg["subs_path"]).expanduser()
            return path if path.is_file() and path.suffix.lower() in streamer.SUBTITLE_EXTS else None
        if mode != "auto":
            return None
        found = streamer.find_subtitles(video)
        if found is None:
            found = subtitle_search.find_subtitle(
                video, cfg.get("subtitle_search_folders"),
                preferred=cfg.get("preferred_subtitle_languages") or (),
            )
        return found


    def _active_subs(self) -> str | None:
        w = self.w
        mode = w.cfg["subs"]
        if mode == "off" or w.now_playing is None:
            return None
        if mode == "pick":
            path = pathlib.Path(w.cfg["subs_path"]).expanduser()
            return str(path) if path.is_file() else None
        return w._cached_subs(w.now_playing) if mode == "auto" else None


    def _cached_subs(self, path: str) -> str | None:
        w = self.w
        cached_path, cached_result = w._subs_cache
        if cached_path == path:
            return cached_result
        found = w._resolve_subs(pathlib.Path(path))
        result = str(found) if found else None
        w._subs_cache = (path, result)
        return result


    def _subs_status_text(self) -> str:
        w = self.w
        mode = w.cfg["subs"]
        if mode == "off":
            return "Subtitles off"
        if mode == "pick":
            path = w.cfg["subs_path"]
            return f"Using {pathlib.Path(path).name}" if path else "No subtitle file picked yet"
        if mode == "embedded" and w.media is not None:
            saved = settings.TrackSettings.from_config(w.cfg).subtitle_by_file
            selected = saved.get(str(w.media.path), -1)
            chosen = streamer.preferred_embedded_subtitle(w.media, selected)
            return f"Embedded: {chosen.label}" if chosen else "No supported embedded text track; choose a .srt file"
        if w.now_playing:
            found = w._cached_subs(w.now_playing)
            if found:
                return f"Found subtitle: {pathlib.Path(found).name}"
        if w.media is not None and w.media.subtitle_tracks:
            chosen = streamer.preferred_embedded_subtitle(w.media)
            if chosen is not None:
                return f"MKV embedded text available: {chosen.label}"
            return "Bitmap subtitles are not supported; load an .srt file"
        return "Matches an external subtitle file or selects a compatible MKV text track"

    @classmethod
    def install(cls, window) -> "AvController":
        """Bind every method onto ``window`` and return the controller."""
        controller = cls(window)
        for name in AV_CONTROLLER_METHODS:
            setattr(window, name, getattr(controller, name))
        return controller


AV_CONTROLLER_METHODS = ('_apply_volume_icon', '_commit_volume', '_reject_volume', '_nudge_volume', '_on_mute', 'toggle_mute', '_apply_audio_track_choice', '_apply_subtitle_track_choice', '_apply_picture_choice', '_resolve_subs', '_active_subs', '_cached_subs', '_subs_status_text')
