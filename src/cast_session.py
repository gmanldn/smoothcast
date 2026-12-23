#!/usr/bin/env python3
"""Cast sessions, transport, seeking and window modes."""
from __future__ import annotations

import owner_loop  # the state owner's timers: GLib on the desktop, OwnerLoop headless (#2007)
import logging
import pathlib
import queue_successor
import recency_map

from cast_ab_repeat_ui import AbRepeatUiMixin
from cast_path import CastPathMixin
from remote_url_handoff import RemoteUrlHandoffMixin
from cast_session_controls import SessionControlsMixin

import secrets

import castctl
import command_trace

import dlna

import streamer
import low_end_policy

import audio_delay
import subtitle_delay
import subtitle_style

import subtitle_restart

import playback_state
import settings


import progress_model


import stream_watchdog

import hls_pause_recovery
import picture_adjustments
import picture_probe

import reliability_metrics
import session_plan

import cast_failure_code

from castctl import fmt_time
from config_persistence import save_config
from ui_async import Async


class SessionMixin(CastPathMixin, SessionControlsMixin, AbRepeatUiMixin, RemoteUrlHandoffMixin):
    # Engine-owned state, not a host dependency: a GTK-free HeadlessHost inherits this default.
    _supervised_encoder_session = None

    def _sync_encoder_supervision(self, session) -> None:
        """Expose the current HLS encoder to the app supervisor (#2901).

        The session remains the owner of recovery and shutdown. The supervisor
        observes the process and reports an exit; it does not invent a second
        cast restart path.
        """
        previous = getattr(self, "_supervised_encoder_session", None)
        if previous is session:
            return
        if previous is not None:
            import app_supervisor
            app_supervisor.release(self, "encoder")
        self._supervised_encoder_session = None
        if (session is None or getattr(session, "mode", None) != "transcode"
                or getattr(session, "ffmpeg", None) is None):
            return
        import app_supervisor
        from encoder_supervised import EncoderSupervised

        def restart() -> None:
            raise RuntimeError("encoder restart is owned by the cast session")

        adapter = EncoderSupervised(
            start=restart,
            stop=lambda: None,
            process=lambda: getattr(session, "ffmpeg", None),
        )
        app_supervisor.adopt(self, "encoder", adapter)
        self._supervised_encoder_session = session


    def cast_selected(self) -> None:
        path = None
        if self.selected_index is not None and self.selected_index < len(self.queue):
            candidate = self.queue[self.selected_index]
            if candidate != self.now_playing:
                path = candidate
        if path is None:
            path = self.now_playing
        if path is None:
            self.open_video()
            return
        start_at = self._preview_position if path == self._preview_path and self.session is None else None
        if path == self._local_video_path and self.session is None:
            stream = self._local_stream()
            if stream is not None and stream.is_prepared():
                start_at = max(0.0, stream.get_timestamp() / 1_000_000)
        self._cast_path(pathlib.Path(path), start_at)


    @command_trace.traced("desktop", "stop")
    def stop_stream(self) -> None:
        self._playback_attempt = object()
        if hasattr(self, "_reset_ab_repeat"):
            self._reset_ab_repeat()
        pos = self.tracker.value()
        if self.media is not None and pos is not None:
            recency_map.remember(self.cfg, "positions", self.media.path, pos)
            save_config(self.cfg)
        if self.busy:
            restart_token = getattr(self, "_restart_token", None)
            if restart_token is not None:
                self._restart_stop_token = restart_token
                return
            if self._dlna_cancel is not None:
                self._dlna_cancel.set()
                self.toast("Cancelling cast setup before receiver handoff…")
            return
        if self.external and self.session is None:
            self.toast("External playback is not controlled by SmoothCast", error=True)
            self._refresh_controls()
            return
        if self.session is None and not self.external and self._preview_path is not None:
            self._unload_local_video()
            self._preview_position = 0.0
            self._queue_preview(0.0)
            self._refresh_controls()
            return
        if (self.session is None and not self.external
                and self.device_state in {"IDLE", "OFFLINE", "UNKNOWN"}):
            self._refresh_controls()
            return
        self._record_watch("stop")
        import install_store  # deferred: keep the SQLite activity store out of the GUI start path (#463)
        install_store.record_event("cast_stop")
        self.busy = True
        self._refresh_controls()
        device = self._device()
        session = self.session
        attempt = self._playback_attempt
        state = session.state if session is not None else None
        # Preserve the detached stream's identity for receiver observations
        # until Stop finishes. A replacement still invalidates this attempt.
        stop_context = (attempt, state)
        self._stop_context = stop_context
        self.session = None
        self._sync_encoder_supervision(None)

        renderer = self._dlna_renderer(device)

        def current():
            return (getattr(self, "_playback_attempt", attempt) is attempt
                    and not self.external and not self._closing)

        def work():
            if not current():
                if session is not None:
                    session.stop(device, send_stop=False)
                return False
            if session is not None:
                send_stop = True
                if state is not None and state.mode == "transcode":
                    # Verify receiver ownership off the GTK thread before Stop.
                    try:
                        observed = castctl.info(device)
                    except (OSError, ValueError, TypeError):
                        observed = None
                    send_stop = playback_state.hls_session_matches(
                        observed, state.stream_url, state.title,
                    )
                elif state is not None and state.mode == "direct":
                    # Direct Casts have no managed URL; use the exact content
                    # id confirmed when playback started. Missing status or
                    # identity means local cleanup only.
                    try:
                        observed = castctl.info(device, timeout=2)
                    except (OSError, ValueError, TypeError, TimeoutError):
                        observed = None
                    content_id = str((observed or {}).get("content_id") or "").strip()
                    owned_content_id = str(getattr(
                        session, "_smoothcast_direct_content_id", "",
                    ) or "").strip()
                    send_stop = bool(
                        owned_content_id and content_id == owned_content_id
                        and playback_state.direct_session_matches(observed, state.title)
                    )
                send_stop = send_stop and current()
                return bool(session.stop(device, send_stop=send_stop))
            if renderer is not None:
                if not current():
                    return False
                dlna.stop(renderer)
                return True
            if not current():
                return False
            ok, _message = castctl.stop(device)
            return bool(ok)

        def done(sent_remote_stop):
            if self._stop_context is stop_context:
                self._stop_context = None
            if not current():
                if not sent_remote_stop and not self._closing:
                    self.toast(
                        "Stop of previous playback was not confirmed", error=True,
                    )
                if self.external:
                    self.busy = False
                    self._refresh_controls()
                return
            reliability_metrics.finish_active(
                self, "stopped" if sent_remote_stop else "interrupted", Async.run,
            )
            self.busy = False
            self.tracker.clear()
            self.now_playing = None
            self._finished_handled = False
            self._stop_monitor()
            self._set_levels_hint("")
            self.toast("Stopped" if sent_remote_stop
                       else "Local stream stopped; receiver did not confirm Stop")
            self._console("Stopped casting to TV" if sent_remote_stop
                          else "Retired local stream without receiver Stop confirmation")
            self._rebuild_queue()
            self._refresh_controls()
            self._poll_device()

        def failed(message):
            if self._stop_context is stop_context:
                self._stop_context = None
            if not current():
                if not self._closing:
                    self.toast(f"Stop of previous playback failed: {message}", error=True)
                if self.external:
                    self.busy = False
                    self._refresh_controls()
                return
            self._cast_failed(message)

        Async.run(work, done=done, failed=failed, domain="transport")


    @command_trace.traced("desktop", "play_pause")
    def toggle_play(self) -> None:
        if self.busy:
            return
        if self.external:
            self.toast("External playback is not controlled by SmoothCast", error=True)
            return
        if self.session is None and not self.external:
            self._toggle_local_preview()
            return
        if self.device_state == "OFFLINE":
            self.toast("Receiver offline. Check its power and network connection.", error=True)
            return
        device = self._device()
        session = self.session
        attempt = getattr(self, "_playback_attempt", None)
        renderer = self._dlna_renderer(device)
        want_play = self.device_state not in {"PLAYING", "BUFFERING"}
        if hls_pause_recovery.resume_from_long_pause(self, session, device, renderer, want_play):
            return
        # Serialize transport commands.
        self.busy = True
        self._refresh_controls()

        def current():
            return (not self._closing and self._device() == device
                    and self.session is session and not self.external
                    and getattr(self, "_playback_attempt", attempt) is attempt)

        def work():
            if not current():
                return None
            if renderer is not None:
                if want_play:
                    dlna.play(renderer)
                else:
                    dlna.pause(renderer)
                return True, ""
            if want_play:
                return castctl.play(device)
            return castctl.pause(device)

        def done(result):
            if not current():
                if self.external and self.session is session:
                    self.busy = False
                    self._refresh_controls()
                return  # Closed or replaced cast: never mutate the new UI.
            if result is None:
                return
            self.busy = False
            ok, message = result
            if ok:
                self.tracker.set_state(want_play)
                if want_play:
                    self._resume_monitor()
                else:
                    self._stop_monitor(reset=False)
            else:
                self.toast(message or "Command failed", error=True)
            self._refresh_controls()
            self._poll_device()

        def failed(message):
            if not current():
                if self.external and self.session is session:
                    self.busy = False
                    self._refresh_controls()
                return
            self.busy = False
            self.toast(f"Transport command failed: {message}", error=True)
            self._refresh_controls()
            self._poll_device()

        Async.run(work, done=done, failed=failed, domain="transport")


    @command_trace.traced("desktop", "seek")
    def seek_to(self, target: float, *, feedback_label: str | None = None,
                exact_source_time: bool = False) -> None:
        # Guard before seekbar moves.
        if self.busy:
            if feedback_label is None and not exact_source_time:
                # A click or drag on the bar must not be lost: hold the knob where
                # the user put it and apply the seek the moment the TV is free.
                self._defer_seek(target)
                return
            self.toast("Hold on — finishing the last command")
            return
        if self.external:
            self.toast("The position of an external stream is unknown", error=True)
            return
        target = max(0.0, target)
        duration = self.tracker.duration or (self.media.duration if self.media else 0.0)
        if self._preview_path and self.session is None and not self.external:
            duration = self.queue_durations.get(self._preview_path, duration)
        if duration:
            target = min(target, max(0.0, duration if exact_source_time
                                     else duration - 1.0))
        repeat = getattr(self, "ab_repeat", None)
        if repeat is not None:
            repeat.manual_seek(target)
        session = self.session
        if session is None and self._preview_path is not None:
            if self.seekbar is not None:
                self.seekbar.set_state(target, duration, self.seekbar.buffered)
            self._preview_position = target
            self.elapsed_label.set_text(fmt_time(target))
            self.remaining_label.set_text(f"-{fmt_time(max(0.0, duration - target))}" if duration else "--:--")
            stream = self._local_stream()
            if stream is not None:
                if stream.is_prepared():
                    stream.seek(int(target * 1_000_000))
                else:
                    self._local_start_pending = target
            else:
                self._show_nearest_preview(target)
                self._queue_preview(target)
            if feedback_label:
                self.toast(f"{feedback_label} — {fmt_time(target)} (local preview)")
            return
        if session is None or session.state is None:
            if self.now_playing:
                self._cast_path(pathlib.Path(self.now_playing), target)
            else:
                self.toast("Nothing is playing yet")
            return

        device = self._device()
        renderer = self._dlna_renderer(device) if session.mode == "dlna" else None
        if session.mode == "dlna" and renderer is None:
            self.toast("DLNA receiver disappeared; rescan devices", error=True)
            return
        # Poll to reconcile failed seeks.
        if self.seekbar is not None:
            self.seekbar.set_state(target, duration, self.seekbar.buffered)
        if session.mode == "dlna" or (
            session.mode == "direct" and castctl.is_seekable(self.device_info)
        ):
            attempt = getattr(self, "_playback_attempt", None)
            self.busy = True
            reliability_metrics.begin_seek(self, target)
            self._refresh_controls()
            self.tracker.device_update(target, duration)

            def current():
                return (not self._closing and self._device() == device
                        and self.session is session and not self.external
                        and getattr(self, "_playback_attempt", attempt) is attempt)

            def work():
                if not current():
                    return None
                if renderer is not None:
                    dlna.seek(renderer, target)
                    return True, ""
                return castctl.seek(device, target)

            def done(result):
                if not current():
                    if self.external and self.session is session:
                        self.busy = False
                        self._refresh_controls()
                    return
                if result is None:
                    return
                self.busy = False
                ok, message = result
                if ok:
                    self.toast(f"{feedback_label} — {fmt_time(target)}" if feedback_label
                               else f"Jumped to {fmt_time(target)}")
                else:
                    reliability_metrics.cancel_seek(self)
                    self.toast(message or "Seek failed", error=True)
                self._refresh_controls()
                self._poll_device()

            def failed(message):
                if not current():
                    if self.external and self.session is session:
                        self.busy = False
                        self._refresh_controls()
                    return
                self.busy = False
                reliability_metrics.cancel_seek(self)
                self.toast(f"Seek failed: {message}", error=True)
                self._refresh_controls()
                self._poll_device()

            Async.run(work, done=done, failed=failed, domain="transport")
            return

        self.busy = True
        self._refresh_controls()
        self.toast(f"{feedback_label} — seeking…" if feedback_label
                   else f"Restarting stream at {fmt_time(target)}…")
        self.tracker.device_update(target, duration)
        self._restart_at(session, target, feedback_label=feedback_label)

    def _defer_seek(self, target: float) -> None:
        self._deferred_seek = max(0.0, target)
        self._deferred_seek_attempt = getattr(self, "_playback_attempt", None)
        self._deferred_seek_ticks = 0
        if not getattr(self, "_deferred_seek_timer", 0):
            self._deferred_seek_timer = owner_loop.timeout_add(100, self._retry_deferred_seek)

    def _retry_deferred_seek(self) -> bool:
        target = getattr(self, "_deferred_seek", None)
        attempt = getattr(self, "_deferred_seek_attempt", None)
        self._deferred_seek_ticks = getattr(self, "_deferred_seek_ticks", 0) + 1
        current_attempt = getattr(self, "_playback_attempt", None)
        if (target is not None and attempt is current_attempt and self.busy
                and (getattr(self, "_restart_token", None) is not None
                     or self._deferred_seek_ticks < 150)
                and not getattr(self, "_closing", False)):
            return True  # owned restarts may outlast the ordinary transport timeout
        self._deferred_seek = None
        self._deferred_seek_attempt = None
        self._deferred_seek_timer = 0
        if (target is not None and attempt is current_attempt and not self.busy
                and not getattr(self, "_closing", False)):
            self.seek_to(target)
        return False

    def _restart_at(self, session, target: float, *, speed_override: float | None = None,
                    audio_track_override: int | None = None,
                    embedded_subtitle_override: int | None = None,
                    uploaded_subtitle: tuple[bytes, str] | None = None,
                    resume_after_pause: bool = False,
                    feedback_label: str | None = None) -> None:
        if getattr(self, "external", False):
            self.busy = False
            self._refresh_controls()
            return
        if session.mode == "dlna":
            self.busy = False
            if uploaded_subtitle is not None:
                self.toast("This receiver does not support uploaded subtitles", error=True)
                self._refresh_controls()
                return
            self._cast_path(pathlib.Path(session.state.file), target)
            return
        restart_token = object()
        self._restart_token = restart_token
        self._refresh_controls()
        attempt = getattr(self, "_playback_attempt", None)

        def restart_is_current() -> bool:
            current_session = getattr(self, "session", session)
            return (getattr(self, "_restart_token", None) is restart_token
                    and getattr(self, "_playback_attempt", None) is attempt
                    and not getattr(self, "external", False)
                    and not getattr(self, "_closing", False)
                    and current_session is session)

        def stop_after_restart() -> bool:
            if getattr(self, "_restart_stop_token", None) is not restart_token:
                return False
            self._restart_stop_token = None
            if (getattr(self, "_restart_token", None) is not restart_token
                    or self.session is not session or self.external or self._closing
                    or self._device() != device):
                return False
            self._restart_token = None
            self.busy = False
            self.stop_stream()
            return True

        device = self._device()
        device_ip = self._device_host(device)
        state = session.state
        file_path = pathlib.Path(state.file) if state else None
        title = state.title if state else (file_path.stem if file_path else "video")
        cfg = dict(self.cfg)  # frozen before background restart
        typed = settings.Settings.from_config(cfg)
        picture_config = picture_adjustments.for_path(cfg, file_path)
        enhancement = picture_adjustments.enhancement_preset(cfg, file_path)
        audio = self.cfg["audio"]
        speed = (
            float(speed_override) if speed_override is not None
            else float(state.speed) if state and state.speed
            else typed.playback.speed
        )
        rotation = int(self.cfg.get("rotation", 0))
        aspect_mode = getattr(state, "aspect_mode", "original")
        audio_track = (
            audio_track_override if audio_track_override is not None
            else state.audio_track_index if state else -1
        )
        delay = subtitle_delay.get(self.cfg, file_path)
        # Validate captions before teardown.
        media = self.media if (self.media and file_path and self.media.path == file_path) else None
        was_paused = (not resume_after_pause and
                      (self.device_state == "PAUSED" or
                       (self.tracker.known and not self.tracker.playing)))

        import subtitle_encoding
        sidecars = getattr(session, "uploaded_sidecars", None)
        if not isinstance(sidecars, subtitle_encoding.CastSidecars):
            sidecars = None

        def work():
            if not restart_is_current():
                return None
            if uploaded_subtitle is None:
                return restart_work(None)
            if sidecars is None or embedded_subtitle_override is not None or state is None:
                raise streamer.StreamError("Uploaded subtitles require an active cast and one selection")
            pending = sidecars.stage(*uploaded_subtitle)
            try:
                return restart_work(pending)
            finally:
                sidecars.discard_pending(pending)

        def restart_work(pending):
            nonlocal media
            if not restart_is_current():
                return None
            if media is None:
                media = streamer.ffprobe(file_path)
            if pending is not None and (media.is_audio_only or not media.has_video):
                raise streamer.StreamError("Uploaded captions require video playback")
            captions = subtitle_restart.validate_restart(
                state, media, delay, embedded_subtitle_override,
                **({"uploaded_override": pending} if pending is not None else {}))
            retained = captions.external if sidecars is not None and sidecars.owns(captions.external) else None
            if retained is not None:
                subtitle_encoding.validate_staged_upload(retained)
            streamer.require_compatible_ffmpeg()
            enhancement_filters: tuple[str, ...] = ()
            if enhancement != "off":
                plan = picture_probe.enhancement_plan(
                    enhancement, streamer.media_tools.resolve_media_tool("ffmpeg"))
                if plan.reason:
                    raise streamer.StreamPreparationError(
                        f"{plan.reason} Keep the current playback unchanged, or choose Off.",
                        code="ffmpeg.enhancement_unavailable",
                    )
                enhancement_filters = plan.filters
            if not restart_is_current():
                return None
            if retained is None:
                session.stop(device, send_stop=False)
            else:
                try:
                    session.stop(device, send_stop=False, preserve_uploaded_subtitle=retained)
                except Exception:  # noqa: BLE001 - preserve primary teardown failure
                    if session.state is None:
                        sidecars.discard_active(retained)
                    raise
            if not restart_is_current():
                if retained is not None:
                    sidecars.discard_active(retained)
                return None
            try:
                session.start_transcode(
                    media, target, device=device,
                    quality=low_end_policy.effective_quality(cfg, media),
                    audio_profile=audio, subs_file=captions.external,
                    burn_subs=captions.burn, title=title,
                    audio_gain_db=typed.audio.gain,
                    audio_loudness=typed.audio.loudness,
                    device_ip=device_ip,
                    speed=speed,
                    rotation=rotation,
                    **({"aspect_mode": aspect_mode} if aspect_mode != "original" else {}),
                    embedded_subtitle_index=captions.embedded_index,
                    audio_track_index=audio_track,
                    subtitle_delay_ms=captions.delay_ms,
                    subtitle_preset=subtitle_style.from_config(self.cfg),
                    audio_delay_ms=audio_delay.get(self.cfg, file_path, typed.audio.audio_sync_ms),
                    music_autogain=settings.AudioSettings.from_config(self.cfg).music_autogain,
                    picture_config=picture_config,
                    picture_enhancement_filters=enhancement_filters,
                    **({"master_strip": typed.audio} if streamer.master_audio_active(typed.audio) else {}),
                )
            except Exception:  # noqa: BLE001 - preserve the primary restart-startup failure after best-effort teardown
                # Preserve the startup failure; cleanup must not replace it.
                try:
                    session.stop(device, send_stop=False)
                except Exception as cleanup_error:  # noqa: BLE001 - preserve startup failure
                    logging.getLogger(__name__).warning(
                        "Cast restart cleanup failed (%s)", type(cleanup_error).__name__)
                raise
            if was_paused and restart_is_current():
                # Preserve pause.
                try:
                    castctl.pause(device)
                except (OSError, ValueError, TypeError):
                    pass
            return session, media

        def done(result):
            if stop_after_restart():
                return
            if result is None or not restart_is_current():
                if getattr(self, "session", session) is session:
                    self.busy = False
                    self._refresh_controls()
                return
            if getattr(self, "_restart_token", None) is restart_token:
                self._restart_token = None
            _session, media_result = result
            self._sync_encoder_supervision(_session)
            self.media = media_result
            self._update_audio_choices(media_result)
            self.busy = False
            gain = _session.state.audio_gain_db if _session.state else 0.0
            chain, hint = streamer.monitor_summary(
                audio, gain, streamer.state_loudness(_session.state))
            if streamer.master_audio_active(typed.audio):
                master_filters = (streamer.eq_filters(typed.audio)
                                  + streamer.master_strip_filters(typed.audio))
                emitted = getattr(_session, "audio_chain", None)
                if isinstance(emitted, list) and emitted:
                    chain = list(emitted)
                elif master_filters:
                    chain = chain + master_filters
                if master_filters:
                    hint += (" · Manual master EQ" if typed.audio.strip_mode == "manual"
                             else " · Saved EQ")
            self._start_monitor(media_result.path, target, chain)
            self._set_levels_hint(hint)
            self.tracker.start(target, media_result.duration, not was_paused, rate=speed)
            if self.session is _session and not self._closing:
                if feedback_label:
                    self.toast(f"{feedback_label} — {fmt_time(target)}")
                elif speed_override is not None:
                    self.toast(f"Speed {speed:g}x applied")
            self._refresh_controls()
            self._poll_device()

        def failed(message):
            if stop_after_restart():
                return
            if not restart_is_current():
                if getattr(self, "session", session) is session:
                    self.busy = False
                    self._refresh_controls()
                return
            if getattr(self, "_restart_token", None) is restart_token:
                self._restart_token = None
            if self.session is session and session.active():
                self.busy = False
                self.toast(f"Restart cancelled: {message}", error=True)
                self._console(f"Original cast preserved: {message}")
                self._refresh_controls()
            else:
                self._cast_failed(message)

        Async.run(work, done=done, failed=failed, domain="media")


    def on_next(self) -> None:
        target = session_plan.next_target(self.queue, self.now_playing)
        if target is not None:
            self._cast_path(target, 0.0)


    def on_prev(self) -> None:
        plan = session_plan.prev_plan(self.queue, self.now_playing)
        if plan.path is not None:
            # Keep now_playing unchanged until cast acceptance.
            self._cast_path(plan.path, 0.0)
        elif plan.restart:
            self.seek_to(0.0)


    def _toggle_loop(self) -> None:
        """The Loop menu action changes only repeat-one, never playlist I/O."""
        self.cfg["loop"] = not settings.PlaybackSettings.from_config(self.cfg).loop
        save_config(self.cfg)
        self.toast("Repeat current video on" if self.cfg["loop"] else "Repeat off")


    def _set_speed(self, speed: float) -> None:
        speed = session_plan.clamp_speed(speed)
        session = self.session
        if session is not None and session.state is not None:
            if self.busy:
                # Reject live changes without saving them.
                self.toast("Hold on — finishing the last command")
                return
            self.cfg["playback_speed"] = speed
            save_config(self.cfg)
            self.busy = True
            self._refresh_controls()
            position = self.tracker.value() or 0.0
            duration = self.tracker.duration or (self.media.duration if self.media else 0.0)
            self.tracker.device_update(position, duration)
            # Preserve source time when changing playback speed.
            self.toast(f"Applying speed {speed:g}x…")
            self._restart_at(session, position, speed_override=speed)
        else:
            self.cfg["playback_speed"] = speed
            save_config(self.cfg)
            self.toast(f"Speed {speed}x")


    def _on_finished(self) -> None:
        self._playback_attempt = object()
        if hasattr(self, "_reset_ab_repeat"):
            self._reset_ab_repeat()
        reliability_metrics.finish_active(self, "completed", Async.run)
        self._record_watch("completed")
        self._stop_monitor()
        self._set_levels_hint("")
        item = self.now_playing
        session, self.session = self.session, None
        self._sync_encoder_supervision(None)
        # Block new commands until the old HLS server and media are cleaned up.
        self.busy = session is not None
        self._refresh_controls()
        playback = settings.PlaybackSettings.from_config(self.cfg)
        following = session_plan.finish_plan(
            item, self.queue, repeat_current=playback.loop,
            auto_next=bool(self.cfg.get("autonext")),
            repeat_all=playback.loop_all,
            successor=queue_successor.removed_successor(self, item),
        )
        if following.next_path is not None:
            next_path = following.next_path
            self.now_playing = str(next_path)
            self.toast(following.toast)

            def advance(_result=None):
                # Release the guard only after old stream cleanup.
                self.busy = False
                if getattr(self, "_closing", False):
                    return  # quitting: do not start another cast after shutdown began
                self._cast_path(next_path, 0.0)

            if session is not None:
                device = self._device()
                Async.run(
                    lambda: session.stop(device, send_stop=False),
                    done=advance,
                    failed=lambda msg: self._cast_failed(f"Queue cleanup: {msg}"),
                )
            else:
                owner_loop.idle_add(lambda: (advance(), False)[1])
            return

        if session is not None:
            device = self._device()
            def cleaned(_result):
                self.busy = False
                if settings.PlaybackSettings.from_config(self.cfg).auto_shutdown:
                    self.close()
                else:
                    self._refresh_controls()

            def failed(message):
                self.busy = False
                self.toast(f"Cleanup failed: {message}", error=True)
                self._refresh_controls()

            # Don't stop after confirmed IDLE; another app may have started.
            Async.run(
                lambda: session.stop(device, send_stop=False),
                done=cleaned, failed=failed,
            )
        elif settings.PlaybackSettings.from_config(self.cfg).auto_shutdown:
            owner_loop.idle_add(lambda: (self.close(), False)[1])
        self.tracker.clear()
        self.now_playing = None
        self.toast("Finished")
        self._notify("finished", item or "")
        self._rebuild_queue()
        self._refresh_controls()


    def _maybe_finished(self) -> None:
        # Device IDLE confirms end; FFmpeg exit does not.
        if self._finished_handled or self.busy or self.session is None:
            return
        self._finished_handled = True
        self._on_finished()


    def _tick(self) -> bool:
        previewing = self.session is None and not self.external and self._preview_path is not None
        duration = self.tracker.duration or (self.media.duration if self.media else 0.0)
        if previewing and not duration:
            duration = self.queue_durations.get(self._preview_path, 0.0)
        position = self._preview_position if previewing else self.tracker.value()
        if self.external:
            position, duration = self._portal_timing()
        if previewing:
            stream = self._local_stream()
            if stream is not None and stream.is_prepared():
                if stream.get_playing() and not self.seekbar.scrubbing and not stream.is_seeking():
                    self._preview_position = max(0.0, stream.get_timestamp() / 1_000_000)
                    position = self._preview_position
                if not duration and stream.get_duration() > 0:
                    duration = stream.get_duration() / 1_000_000
        buffered = None
        snapshot = progress_model.EMPTY
        if self.session and self.session.mode == "transcode" and self.session.state:
            # Reuse one snapshot for the seekbar and details.
            snapshot = self.session.progress()
            buffered = playback_state.absolute_encoded_position(
                self.session.state.offset, snapshot.out_time, duration,
                speed=self.session.state.speed,
            )
        deferred = getattr(self, "_deferred_seek", None)
        if deferred is not None and not self.external:
            position = deferred  # the knob stays where the user clicked
        # Pure watchdog: no blocking I/O on the GTK tick.
        stream_watchdog.recover_window(self, snapshot, position)
        self.seekbar.set_state(position, duration, buffered,
                               unknown_length=self.external and position is not None)
        if position is not None:
            local_stream = self._local_stream() if previewing else None
            playing = (bool(local_stream and local_stream.get_playing())
                       if previewing else self.tracker.playing)
            playing = playing and not self.busy and not self.external
            target = self.ab_repeat.boundary_target(position, playing=playing)
            if target is not None:
                self.seek_to(target, feedback_label="A–B repeat", exact_source_time=True)
            elif previewing and duration and position >= duration:
                self._reset_ab_repeat()
        if not getattr(self.seekbar, "scrubbing", False):
            if position is not None:
                elapsed = fmt_time(position)
                if self.elapsed_label.get_text() != elapsed:
                    self.elapsed_label.set_text(elapsed)
                if self.external:
                    remaining = (getattr(self, "_external_duration_label", None)
                                 or playback_state.external_length_label(self.device_info))
                elif duration:
                    remaining = f"-{fmt_time(duration - position)}"
                else:
                    remaining = "--:--"
                if self.remaining_label.get_text() != remaining:
                    self.remaining_label.set_text(remaining)
            else:
                elapsed = "--:--"
                remaining = ((getattr(self, "_external_duration_label", None)
                              or playback_state.external_length_label(self.device_info))
                             if self.external else "--:--")
                if self.elapsed_label.get_text() != elapsed:
                    self.elapsed_label.set_text(elapsed)
                if self.remaining_label.get_text() != remaining:
                    self.remaining_label.set_text(remaining)
        self._update_transport_icon()
        self._update_details(snapshot)
        self._publish_portal_status()
        return True


    def _on_direct(self, switch, _param) -> None:
        if self._syncing:
            return
        self.cfg["direct"] = switch.get_active()
        save_config(self.cfg)
        self._refresh_direct_note()


    def _on_keep(self, switch, _param) -> None:
        if self._syncing:
            return
        self.cfg["keep_streaming"] = switch.get_active()
        save_config(self.cfg)


    def _on_autonext(self, switch, _param) -> None:
        self.cfg["autonext"] = switch.get_active()
        save_config(self.cfg)


    def _adopt_session(self) -> bool:
        import math

        def finite_seconds(value):
            if isinstance(value, bool):
                return None
            try:
                seconds = float(value)
            except (TypeError, ValueError, OverflowError):
                return None
            return seconds if math.isfinite(seconds) and seconds >= 0 else None

        state = streamer.load_session()
        if state is None:
            return False
        session = streamer.Session()
        session.restore(state)
        # Match saved receiver.
        if state.device != self._device():
            return False
        # Check HLS/server ownership off-thread.
        if not session.active() and session.mode != "transcode":
            streamer.clear_session()
            return False
        # Verify stream identity before exposing controls.
        if self.session is not None or getattr(self, "_adopting_session", None) is not None:
            return False
        preview_generation = getattr(self, "_preview_generation", None)
        def selection_changed():
            # Recovery is only a fallback for the startup selection. Once the
            # user chooses another queue item, that newer intent owns the UI.
            if (preview_generation is not None
                    and getattr(self, "_preview_generation", None) != preview_generation):
                return True
            preview = getattr(self, "_preview_path", None)
            if preview is not None and str(preview) != str(state.file):
                return True
            selected = getattr(self, "selected_index", None)
            queue = getattr(self, "queue", ())
            if selected is not None and 0 <= selected < len(queue):
                return str(queue[selected]) != str(state.file)
            return False

        if selection_changed():
            return False
        self._adopting_session = session
        device = self._device()
        rate = state.speed if session.mode == "transcode" else 1.0
        def probe():
            current = None
            info = None
            try:
                info = castctl.info(device)
                if info:
                    current = finite_seconds(info.get("current_time"))
            except (OSError, TypeError, ValueError, OverflowError):
                current = None
            if session.mode == "direct" and not playback_state.direct_owned_matches(
                info, state.title, state.direct_content_id,
            ):
                return None, 0.0, info
            if session.mode == "transcode" and (
                not playback_state.hls_session_matches(info, state.stream_url, state.title)
                or (not session.active() and not session.recoverable_hls())
            ):
                return None, 0.0, info
            media = streamer.ffprobe(pathlib.Path(state.file))
            return media, current, info

        def probed(result):
            if getattr(self, "_adopting_session", None) is not session:
                return  # A newer recovery attempt superseded this one.
            self._adopting_session = None
            if (self.session is not None or self.busy or self._cast_starting
                    or self._closing or state.device != self._device()
                    or selection_changed()):
                return  # User changed the target or started a different cast.
            media, current, info = result
            if media is None or (
                session.mode == "direct" and not playback_state.direct_owned_matches(
                    info, state.title, state.direct_content_id,
                )
            ) or (
                session.mode == "transcode" and not playback_state.hls_session_matches(
                    info, state.stream_url, state.title,
                )
            ):
                # Retain state on an unreachable receiver; clear only known mismatches.
                if info is not None:
                    streamer.clear_session()
                self.toast("Previous cast could not be verified")
                self._refresh_controls()
                self._poll_device()
                return
            # Expose controls only after receiver identity is confirmed.
            if session.mode == "direct":
                session._smoothcast_direct_content_id = state.direct_content_id
            self.session = session
            self._sync_encoder_supervision(session)
            self.external = False
            self.now_playing = state.file
            if state.file not in self.queue:
                self._room_service.submit_queue(
                    secrets.token_hex(8), "add", [state.file],
                )
                self._rebuild_queue()
            self.toast(f"Reconnected to {pathlib.Path(state.file).name}")
            self.media = media
            # The saved/probed source length is independent of the receiver's
            # HLS presentation length. Wall time since LOAD includes pauses
            # and buffering, so it is not evidence of the current position.
            duration = finite_seconds(state.duration) or finite_seconds(media.duration) or 0.0
            state.duration = duration
            absolute = None
            if current is not None:
                absolute = (
                    playback_state.absolute_encoded_position(
                        state.offset, current, duration, speed=rate,
                    )
                    if session.mode == "transcode" else current
                )
            if absolute is not None:
                self.tracker.start(
                    min(absolute, duration) if duration else absolute,
                    duration, (info or {}).get("player_state") == "PLAYING", rate=rate,
                )
            else:
                # Preserve runtime but withhold seekability until a valid
                # receiver observation arrives; do not invent a playhead.
                self.tracker.clear()
                self.tracker.duration = duration
            gain = state.audio_gain_db
            if session.mode == "transcode":
                chain, hint = streamer.monitor_summary(
                    state.audio, gain, streamer.state_loudness(state))
                saved_audio = streamer.state_master_strip(state)
                master_filters = (streamer.eq_filters(saved_audio)
                                  + (streamer.master_strip_filters(saved_audio)
                                     if getattr(state, "strip_mode", "autogain") == "manual" else []))
                if master_filters:
                    chain += master_filters
                    hint += (" · Manual master EQ" if getattr(state, "strip_mode", "autogain") == "manual"
                             else " · Saved EQ")
            else:
                chain = []
                hint = "Original audio (direct play)"
            position = self.tracker.value()
            self._start_monitor(media.path, state.offset if position is None else position, chain)
            self._set_levels_hint(hint)
            self._set_now_playing_labels(media, session)
            self._poll_device()

        def failed(message):
            if getattr(self, "_adopting_session", None) is not session:
                return
            self._adopting_session = None
            if (self.session is not None or self.busy or self._cast_starting
                    or self._closing or state.device != self._device()
                    or selection_changed()):
                return
            self._console(f"Saved cast inspection failed: {message}")

        Async.run(probe, done=probed, failed=failed, domain="status")
        self._refresh_controls()
        self._poll_device()
        return False






    def _cast_failed(self, message: str) -> None:
        import cast_recovery  # deferred: recovery planning is off the GUI start path (#463)
        import install_store  # deferred: keep the SQLite activity store out of the GUI start path (#463)
        self._playback_attempt = object()
        # A controlled result vocabulary only: never the raw message (may hold a path).
        install_store.record_event("cast_failed")
        # Observe before the tracker is cleared; never alters the failure path.
        self._recovery_plan = cast_recovery.plan_for_window(self, message)
        try:  # remember this failed (receiver, mode) so the planner never re-offers it
            self._cast_tried = session_plan.record_attempt(
                getattr(self, "_cast_tried", []), self._device(),
                getattr(self, "_attempt_mode", "direct"))
        except Exception:  # noqa: BLE001 - bookkeeping must never break failure handling
            self._cast_tried = list(getattr(self, "_cast_tried", []))  # keep prior attempts
        self._dlna_cancel = None
        reliability_metrics.fail_attempt(self, Async.run)
        reliability_metrics.finish_active(self, "failed", Async.run)
        self.busy = False
        self._stop_monitor()
        self._set_levels_hint("")
        if self.session is not None and not self.session.active():
            self.session = None
        if self.session is None:
            self.tracker.clear()
            self._finished_handled = False
        retry = self._retry_action()
        option = self._recovery_plan.primary if retry and self._recovery_plan else None
        why = f" — {option.reason}" if option is not None and option.kind != "retry" else ""
        self.toast(f"Cast failed: {message}{why}", error=True, **({"action": retry} if retry else {}))
        self._console(f"Cast failed [{cast_failure_code.note(message)}]: {message}")
        if self._recovery_plan is not None:
            self._console(cast_recovery.summary_line(self._recovery_plan))
        self._notify("error", message)
        self._refresh_controls()


    def _skip(self, delta: float) -> None:
        preview = (self.session is None and self._preview_path is not None
                   and not self.external)
        position = self._preview_position if preview else self.tracker.value()
        if position is None:
            self.toast("Position unknown — nothing to skip in")
            return
        self.seek_to(position + delta)
