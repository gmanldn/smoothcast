#!/usr/bin/env python3
"""Cast path orchestration, split from ``cast_session`` to keep modules readable.

``_cast_path`` decides how a chosen media item is cast (direct, transcode, DLNA,
subtitle/audio handling). It lives in its own mixin so ``cast_session.py`` stays
within the readability budget; ``MainWindow`` composes both mixins.
"""
from __future__ import annotations

from concurrent.futures import wait as wait_futures

import pathlib
import threading

from async_jobs import UserFacingError
from ui_async import Async
from utils import pretty_title

import audio_delay
import paths
import capability_gate
import cast_failure_code
import castctl
import command_trace
import direct_probe
import decoder_fallback
import dlna
import errors
import fingerprint
import hdr_tonemap
import low_end_policy
import picture_adjustments
import picture_probe
import playback_state
import preflight
import queue_metadata
import receiver_memory
import receiver_profiles
import reliability_metrics
import server_films
import settings
import streamer
import subtitle_delay
import subtitle_style
import watch_history
import task_runtime


CONFIG_DIR = paths.config_dir()  # GTK-free owner (#2007); kept as a name so tests can point it elsewhere

def observe_ladder(media: object, model: object, *, direct: bool) -> dict | None:
    """Observe-only decoder-ladder choice for the probed *media* (#8200 slice 1).

    Reads facts already probed for the capability gate; never raises and never
    changes the playback decision. *direct* is the decision actually taken.
    Returns ``{"rung", "reason"}`` (reason is user-visible) or None.
    """
    try:
        _label, caps = receiver_profiles.profile_for_cast_model(model)
        streams = []
        if getattr(media, "vcodec", ""):
            streams.append({"kind": "video", "codec": media.vcodec})
        for track in getattr(media, "audio_streams", None) or ():
            streams.append({"kind": "audio", "codec": getattr(track, "codec", "")})
        if not any(s["kind"] == "audio" for s in streams) and getattr(media, "acodec", ""):
            streams.append({"kind": "audio", "codec": media.acodec})
        supported = {"video": caps.video_codecs or (), "audio": caps.audio_codecs or ()}
        step, _plan = decoder_fallback.plan_step(
            streams, supported, () if direct else ("direct",),
            unavailable={"remux": "not offered by this build yet"})
        return {"rung": step.rung, "reason": step.reason}
    except Exception:  # noqa: BLE001 - observation must never affect playback
        return None


def delivered_step(media: object, session: object, *, direct: bool) -> dict:
    """What actually started, for the room to read (#8200); the ladder only predicts.

    HLS always re-encodes audio, and video unless the session says it copied it.
    """
    if direct:
        rung, reason = "direct", decoder_fallback.REASONS["direct"]
    elif getattr(media, "is_audio_only", False):
        rung, reason = "transcode", "Re-encoding the audio; quality may be reduced."
    elif getattr(session, "video_copied", False) is True:
        rung, reason = "selective", "Video is copied unchanged; audio is re-encoded."
    else:
        rung, reason = "transcode", decoder_fallback.REASONS["transcode"]
    return {"media": media, "rung": rung, "reason": reason}


def _ladder_fields(host: object, media: object) -> dict:
    ladder = getattr(host, "_decoder_ladder", None)
    if isinstance(ladder, dict) and ladder.get("media") is media:
        return {"rung": ladder["rung"], "rung_reason": ladder["reason"]}
    return {}


def not_for_receivers(path: pathlib.Path) -> str:
    """Why this film is not sent to a receiver, or ""."""
    return server_films.refusal(path)


class CastPathMixin:
    @command_trace.traced("desktop", "cast")
    def _cast_path(self, path: pathlib.Path, offset: float | None = None) -> str | None:
        """Submit cast preparation; return a safe reason for immediate rejection.

        None means the background preparation was submitted, not that the
        receiver is playing. Desktop callers already receive toast feedback.
        """
        from command_trace import stage as trace_stage

        if reason := not_for_receivers(path):
            trace_stage("rejected", code=415)
            self.toast(reason, error=True)
            return reason
        import install_store  # deferred: keep the SQLite activity store out of the GUI start path (#463)
        install_store.record_event("cast_start")
        # None resumes; zero rewinds.
        offset = playback_state.start_offset(
            offset, watch_history.saved_position(
                self.cfg, path, fingerprint.KEYS.get(path)))
        if self.busy:
            trace_stage("rejected", code=409)
            reason = "Hold on — finishing the last command"
            self.toast(reason)
            return reason
        if not self._device().strip():
            trace_stage("rejected", code=400)
            reason = "Choose a TV or speaker before casting"
            self.toast(reason, error=True)
            return reason
        self._last_cast_path = path  # for the failure toast's one-click retry
        if str(path) == self._local_video_path and self.session is None:
            stream = self._local_stream()
            if stream is not None and stream.is_prepared():
                offset = max(0.0, stream.get_timestamp() / 1_000_000)
        self._unload_local_video()
        self.local_playback.stop()
        self._preview_generation += 1
        self._preview_pending = None
        self._preview_position = offset
        self._playback_attempt = object()
        attempt = self._playback_attempt
        self.busy = True
        self._finished_handled = False
        device = self._device()
        self._cast_feedback = {"receiver": device, "state": "preparing",
                               "message": "Preparing media and connecting to the TV or speaker."}
        renderer = self._dlna_renderer(device)
        reliability_metrics.start_attempt(self, "dlna" if renderer is not None else "cast")
        cancel = threading.Event()
        self._dlna_cancel = cancel
        if renderer is not None:
            self.np_meta.set_text(
                "Preparing DLNA MP4 (may require a full-film conversion). Press Stop to cancel."
            )
            self._console(f"DLNA handoff to {renderer.name}: preparing compatible MP4")
        # Publish cancellability for Cast as well as DLNA before worker submission.
        self._refresh_controls()
        if device.startswith("DLNA · ") and renderer is None:
            trace_stage("rejected", code=404)
            reason = "That TV or speaker is not currently discovered; scan your network again"
            self._cast_preflight_failed(reason)
            return reason
        device_ip = self._device_host(device)
        cfg = dict(self.cfg)  # Background task must use a consistent snapshot.
        typed = settings.Settings.from_config(cfg)
        previous = self.session
        prewarmed_entry = getattr(self, "_media_cache", {}).get(str(path))
        display_name = getattr(self, "_portal_queue_display_names", {}).get(str(path))
        subs_mode = cfg["subs"]
        subtitle_config_keys = ("subs", "subs_path", "subtitle_search_folders",
                                "preferred_subtitle_languages")
        subtitle_config = tuple(
            tuple(value) if isinstance(value, list) else value
            for value in (cfg.get(key) for key in subtitle_config_keys)
        )
        resolved_subs = None
        # Keep immediate validation of an explicitly selected subtitle, but
        # defer automatic directory scanning to the cast worker.
        picked_subs_path = self._resolve_subs(path) if subs_mode == "pick" else None
        if subs_mode == "pick" and picked_subs_path is None:
            trace_stage("rejected", code=422)
            reason = "Selected subtitle file is missing or unsupported; choose a valid .srt"
            self._cast_preflight_failed(reason)
            return reason
        delay = subtitle_delay.get(cfg, path)
        adelay = audio_delay.get(cfg, path, typed.audio.audio_sync_ms)
        preset = subtitle_style.from_config(cfg)
        speed = typed.playback.speed
        rotation = streamer.normalize_rotation(cfg.get("rotation", 0))
        aspect_mode = cfg.get("aspect_override", "original")
        saved_audio = typed.tracks.audio_by_file
        requested_audio = (saved_audio.get(str(path), -1)
                           if isinstance(saved_audio, dict) else -1)
        audio_track = requested_audio if type(requested_audio) is int and requested_audio >= 0 else -1
        learned = receiver_memory.ReceiverMemory(CONFIG_DIR / receiver_memory.STATE_NAME)
        picture_config = picture_adjustments.for_path(cfg, path)
        enhancement = picture_adjustments.enhancement_preset(cfg, path)
        master_filters = (streamer.eq_filters(typed.audio)  # a saved EQ needs the encoder too (#6224)
                          + (streamer.master_strip_filters(typed.audio)
                             if typed.audio.strip_mode == "manual" else []))
        master_active = streamer.master_audio_active(typed.audio)  # EQ, manual strip or compressor (#7033)
        use_direct = (
            # Original ignores the compressor, so a preset never costs it direct play (#10598).
            not master_filters and bool(cfg["direct"]) and cfg["audio"] == "original"
            and speed == 1.0 and rotation == 0 and audio_track < 0 and not adelay
            and picture_adjustments.direct_play_allowed(cfg, path)
            and not getattr(self, "_portal_early", False)
            and not getattr(self, "_force_transcode_once", False)
        )
        self._force_transcode_once = False  # one-shot override from the retry button
        self._attempt_mode = "direct" if use_direct else "transcode"
        if not getattr(self, "_retry_in_flight", False):
            self._cast_tried = []  # a fresh user-initiated cast starts a new attempt history
        self._retry_in_flight = False
        lost_previous = False

        def work():
            nonlocal resolved_subs, lost_previous
            if cancel.is_set():
                raise streamer.StreamError("Cast cancelled before handoff to the TV or speaker")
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
            # These bounded, read-only checks do not depend on one another.
            # Collect in their former order so simultaneous failures keep a
            # predictable user-facing cause.
            runtime = task_runtime.shared()
            scope = runtime.scope(deadline=35.0)

            def guarded(function, completed_stage):
                try:
                    scope.check()
                    if cancel.is_set():
                        raise streamer.StreamError("Cast cancelled before handoff to the TV or speaker")
                    value = function()
                    trace_stage(completed_stage)
                    return value, None
                except Exception as exc:  # noqa: BLE001 - preserve ordered preflight failures
                    return None, exc

            def collect(future):
                if future is None:
                    raise streamer.StreamError("Cast preflight runtime is unavailable")
                while not future.done():
                    if cancel.is_set():
                        scope.cancel()
                        raise streamer.StreamError("Cast cancelled before handoff to the TV or speaker")
                    if scope.cancelled:
                        scope.cancel()
                        raise streamer.StreamError("Cast preflight exceeded its 35 second deadline")
                    wait_futures((future,), timeout=0.05)
                if scope.cancelled:
                    raise streamer.StreamError("Cast preflight exceeded its 35 second deadline")
                value, error = future.result()
                if error is not None:
                    raise error
                if scope.cancelled:
                    raise streamer.StreamError("Cast preflight exceeded its 35 second deadline")
                return value

            trace_stage("preflight_started")
            subs_future = runtime.submit(
                "disk", scope,
                command_trace.propagate(lambda _scope: guarded(
                    lambda: self._resolve_subs(path, config=cfg), "subtitle_scanned")),
            ) if subs_mode == "auto" else None
            media_future = runtime.submit(
                "cpu", scope,
                command_trace.propagate(lambda _scope: guarded(lambda: queue_metadata.media_for_cast(
                    prewarmed_entry, path,
                    lambda source: streamer.ffprobe(source, cancel=cancel),
                ), "media_probed")),
            )
            ffmpeg_future = runtime.submit(
                "disk", scope,
                command_trace.propagate(lambda _scope: guarded(
                    streamer.require_compatible_ffmpeg, "encoder_ready")),
            )
            try:
                subs_path = collect(subs_future) if subs_future is not None else picked_subs_path
                resolved_subs = str(subs_path) if subs_path else None
                media, prewarm_fingerprint = collect(media_future)
                collect(ffmpeg_future)
            except Exception:  # noqa: BLE001 - cancel the sibling checks, then re-raise
                for future in (subs_future, media_future, ffmpeg_future):
                    if future is not None:
                        future.cancel()
                scope.cancel()
                raise
            finally:
                scope.cancel()
            if cancel.is_set():
                raise streamer.StreamError("Cast cancelled before handoff to the TV or speaker")
            burn = subs_path is not None and (
                bool(cfg["burn_subs"]) or subs_path.suffix.lower() not in streamer.CAST_SUBTITLE_EXTS
                or delay != 0 or preset != subtitle_style.DEFAULT
            )
            # Reject an FFmpeg without HDR filters before stopping an owned cast.
            try:
                hdr_tonemap.require_available(media)
            except hdr_tonemap.TonemapUnavailable as exc:
                raise errors.coded(streamer.StreamError(str(exc)), exc.code) from exc
            effective_subs_path, effective_burn = streamer.audio_cast_options(
                media, subs_mode, subs_path, burn, dlna=renderer is not None)
            if audio_track >= 0 and streamer.preferred_audio_track(media, audio_track) is None:
                raise UserFacingError(
                    "The selected audio track is no longer in this film. Choose Auto or another track.",
                    code="media.audio_track_missing",
                )
            music_enabled = streamer.schedule_music_analysis(
                path, media, audio_track, self, cfg)
            embedded = None
            if subs_mode == "embedded" or (subs_mode == "auto" and subs_path is None):
                saved = typed.tracks.subtitle_by_file
                requested = saved.get(str(path), -1) if isinstance(saved, dict) and subs_mode == "embedded" else -1
                embedded = streamer.preferred_embedded_subtitle(media, requested)
                if subs_mode == "embedded" and embedded is None:
                    raise UserFacingError(
                        "The selected subtitle track is unavailable. Choose another track or turn subtitles off.",
                        code="subtitle.unavailable",
                    )
            if path.suffix.lower() == ".mkv":
                # Report caption/decoder failures before touching the receiver.
                fingerprint = preflight.fingerprint(
                    path, audio_track_index=audio_track, subs_file=effective_subs_path,
                    burn_subs=effective_burn,
                    embedded_subtitle_index=embedded.index if embedded else None,
                )
                if fingerprint not in self._preflight_ok:
                    preflight.check_media(
                        media, audio_track_index=audio_track,
                        subs_file=effective_subs_path, burn_subs=effective_burn,
                        embedded_subtitle_index=embedded.index if embedded else None,
                    )
                    if len(self._preflight_ok) >= 256:
                        self._preflight_ok.clear()
                    self._preflight_ok.add(fingerprint)
            if renderer is not None:
                if master_filters:
                    raise UserFacingError("Manual master EQ requires a Cast encoder; reset tone or choose a Cast TV or speaker.",
                                          code="cast.settings_unsupported")
                if speed != 1.0 or rotation != 0:
                    raise UserFacingError(
                        "This TV or speaker needs normal speed and unrotated video. Reset those settings and try again.",
                        code="cast.settings_unsupported",
                    )
                try:
                    media_type = dlna.negotiate_media_type(renderer)
                except dlna.DlnaError as exc:
                    raise UserFacingError(
                        "This TV or speaker has no supported MP4 or MPEG-TS format. Choose another TV or speaker.",
                        code="cast.no_supported_format",
                    ) from exc
                if cancel.is_set():
                    raise dlna.DlnaError("DLNA preparation cancelled")
            if self._closing:
                raise streamer.StreamError("Cast cancelled because SmoothCast is closing")
            if cancel.is_set():
                raise streamer.StreamError("Cast cancelled before replacing current playback")
            if (prewarm_fingerprint is not None and
                    queue_metadata.file_fingerprint(path) != prewarm_fingerprint):
                raise UserFacingError("The queued film changed. Try casting it again.", code="media.changed")
            trace_stage("fenced")  # media and target checks completed before handoff
            # Direct playback needs its original caster until the next LOAD wins.
            defer_direct = (
                previous is not None and renderer is None and previous.mode == "direct"
                and previous.state is not None and previous.state.device == device
            )
            if previous is not None and not defer_direct:
                previous_state = previous.state
                if (previous.mode == "transcode" and previous_state is not None
                        and previous_state.device == device):
                    previous.stop_owned_hls(device, previous_state.stream_url)
                previous.stop(device, send_stop=previous.mode == "dlna")
            if cancel.is_set():
                raise streamer.StreamError("Cast cancelled before handoff to the TV or speaker")
            if self._closing:
                raise streamer.StreamError("Cast cancelled because SmoothCast is closing")
            session = dlna.Session() if renderer is not None else streamer.Session()
            title = queue_metadata.media_title(path, media, display_name, fallback=pretty_title(path))

            def stop_if_cancelled_after_start():
                if defer_direct:
                    previous.stop(device, send_stop=False, replaced=True)
                if cancel.is_set():
                    send_stop = renderer is not None
                    if renderer is None and session.mode == "transcode":
                        # start_transcode returns only after its exact HLS URL
                        # was verified on the receiver.
                        send_stop = True
                    elif renderer is None and session.mode == "direct":
                        try:
                            observed = castctl.info(device, timeout=2)
                        except (OSError, ValueError, TypeError, TimeoutError):
                            observed = None
                        content_id = str((observed or {}).get("content_id") or "").strip()
                        send_stop = bool(
                            getattr(session, "_smoothcast_direct_content_id", "")
                            and content_id == session._smoothcast_direct_content_id
                            and playback_state.direct_session_matches(observed, title)
                        )
                    session.stop(device, send_stop=send_stop)
                    raise streamer.StreamError("Cast cancelled during handoff to the TV or speaker")

            self._decoder_ladder = None
            try:
                if renderer is not None:
                    audio_choice = streamer.preferred_audio_track(media, audio_track)
                    session.start(
                        media, renderer=renderer,
                        local_ip=streamer.host_ip(renderer.host),
                        offset=offset, title=title, subtitle_file=subs_path,
                        embedded_subtitle_index=embedded.index if embedded else None,
                        audio_track=audio_choice.index if audio_choice else 0,
                        subtitle_delay_ms=delay, audio_delay_ms=adelay,
                        cancel=cancel, audio_profile=cfg["audio"], media_type=media_type,
                        **({"aspect_mode": aspect_mode} if aspect_mode != "original" else {}),
                    )
                    stop_if_cancelled_after_start()
                    return session, media
                receiver_key = codec_key = ""
                if renderer is None:
                    try:
                        receiver_key = receiver_memory.receiver_key(
                            uuid=str(cfg.get("device_uuid") or ""), host=device_ip, port=8009)
                        codec_key = receiver_memory.media_signature(
                            media, container=path.suffix.lower().lstrip("."),
                            subtitle_kind=("sidecar" if effective_subs_path else
                                           "embedded" if embedded else "none"))
                    except ValueError:
                        # No stable identity or codec: keep the normal direct decision, and
                        # drop the half-built key so nothing is recorded under it later.
                        receiver_key = codec_key = ""
                model = next((d.model for d in getattr(self, "devices", ()) if d.name == device), "")
                gate_ok, _gate_note = capability_gate.direct_allowed(media, path.suffix, model)
                # A plain Chromecast advertisement can be a first- or
                # second-generation dongle. Use their common H.264 limits.
                if (model.strip().lower() == "chromecast" and media.direct_ok
                        and (media.width > 1920 or media.height > 1080 or media.fps > 60.01
                             or (media.fps > 30.01 and (media.width > 1280 or media.height > 720)))):
                    gate_ok = False
                direct_eligible = (
                    use_direct and offset == 0 and media.direct_ok and not burn and gate_ok
                    and embedded is None and not music_enabled
                    and (aspect_mode == "original" or getattr(media, "is_audio_only", False)))
                ladder = observe_ladder(media, model, direct=direct_eligible)
                if ladder is not None:
                    install_store.record_event(
                        "decoder_rung", {"result": ladder["rung"], "reason": "observed"})
                if receiver_memory.should_try_direct(
                        direct_eligible, learned, receiver_key, codec_key):
                    direct_error = None
                    try:
                        session.start_direct(
                            media, device=device, subs_file=subs_path,
                            subs_disabled=(subs_mode == "off"), title=title,
                            offset=offset, cancel=cancel,
                        )
                    except streamer.StreamPreparationError as exc:
                        if exc.code not in {
                            "cast.command_failed", "cast.playback_unconfirmed",
                        }:
                            raise
                        direct_error = exc
                    # After a successful LOAD use the captured identity, not
                    # a later matching title. Failed LOADs still use the
                    # conservative readiness probe to allow explicit IDLE fallback.
                    direct_id = (getattr(session.state, "direct_content_id", "")
                                 if direct_error is None else None)
                    outcome = direct_probe.verify_direct_start(
                        device, title, content_id=direct_id,
                    )
                    if direct_error is not None and outcome != "rejected":
                        raise direct_error
                    if outcome == "rejected":
                        failed_session, session = session, None
                        failed_session.stop(device, send_stop=False)
                        if (cancel.is_set()
                                or attempt is not getattr(self, "_playback_attempt", None)):
                            raise streamer.StreamError(
                                "Cast cancelled before the HLS fallback started.")
                        # IDLE after a failed command permits the safe fallback,
                        # but does not prove the receiver rejected these media bytes.
                        if receiver_key and direct_id:
                            learned.record(receiver_key, codec_key, "direct", False)
                        session = streamer.Session()
                    else:
                        # The LOAD confirmation recorded the content identity.
                        # Never rebind it from a later title-only status sample.
                        stop_if_cancelled_after_start()
                        if outcome == "accepted" and receiver_key and direct_id:
                            learned.record(receiver_key, codec_key, "direct", True)
                        self._decoder_ladder = delivered_step(media, session, direct=True)
                        return session, media
                try:
                    session.start_transcode(
                        media, offset, device=device,
                        quality=low_end_policy.effective_quality(cfg, media),
                        audio_profile=cfg["audio"], subs_file=effective_subs_path,
                        burn_subs=effective_burn, title=title,
                        audio_gain_db=typed.audio.gain,
                        audio_loudness=typed.audio.loudness,
                        device_ip=device_ip,
                        speed=speed,
                        rotation=rotation,
                        **({"aspect_mode": aspect_mode} if aspect_mode != "original" else {}),
                        embedded_subtitle_index=embedded.index if embedded is not None else None,
                        audio_track_index=audio_track,
                        subtitle_delay_ms=delay, subtitle_preset=preset,
                        audio_delay_ms=adelay,
                        music_autogain=music_enabled,
                        picture_config=picture_config,
                        picture_enhancement_filters=enhancement_filters,
                        **({"master_strip": typed.audio} if master_active else {}),
                        cancel=cancel,
                    )
                except streamer.StreamError as exc:
                    failure = cast_failure_code.user_facing(exc)
                    if failure is exc:
                        raise
                    raise failure from exc
                # start_transcode returned only after verifying our HLS URL on
                # the receiver; a successful FFmpeg/catt launch alone is not proof.
                stop_if_cancelled_after_start()
                if receiver_key:
                    learned.record(receiver_key, codec_key, "hls", True)
                self._decoder_ladder = delivered_step(media, session, direct=False)
                return session, media
            except Exception:  # noqa: BLE001 - cleanup must not mask the primary cast-start failure
                # Preserve the startup failure; cleanup must not replace it.
                if session is not None:
                    try:
                        session.stop(device, send_stop=False)
                    except Exception:  # noqa: BLE001 - cleanup cannot mask startup failure
                        pass
                if defer_direct and previous is self.session and previous.active():
                    if not previous.retain_direct_after_failed_load(device):
                        lost_previous = True
                        previous.stop(device, send_stop=False)
                raise

        def done(result):
            session, media = result
            if attempt is not getattr(self, "_playback_attempt", None):
                # Stop or a newer selection won while this worker was starting.
                # Retire its local resources off the UI thread, and send a
                # receiver Stop only when this session still owns playback.
                def retire_stale_start():
                    state = session.state
                    send_stop = False
                    if state is not None and state.mode == "transcode":
                        try:
                            observed = castctl.info(device)
                        except (OSError, ValueError, TypeError, TimeoutError):
                            observed = None
                        send_stop = playback_state.hls_session_matches(
                            observed, state.stream_url, state.title,
                        )
                    elif state is not None and state.mode == "direct":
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
                    # DLNA has no stable identity in its status response, so
                    # retire local resources without stopping remote playback.
                    session.stop(device, send_stop=send_stop)

                def retired_stale_start(_result=None):
                    if getattr(self, "_dlna_cancel", None) is not cancel:
                        return
                    self._dlna_cancel = None
                    self._cast_starting = False
                    self.busy = False
                    if self._closing:
                        self._finish_delayed_close()
                    else:
                        self._refresh_controls()

                Async.run(
                    retire_stale_start, done=retired_stale_start,
                    failed=lambda _message: retired_stale_start(), domain="transport",
                )
                return
            self._cast_feedback = {"receiver": device, "state": "confirmed",
                                   "message": "The TV or speaker confirmed playback.",
                                   **_ladder_fields(self, media)}
            self._cast_starting = False
            self._dlna_cancel = None
            if self._closing:
                self.session = session
                self._sync_encoder_supervision(session)
                reliability_metrics.accept_attempt(self, session, Async.run)
                reliability_metrics.finish_active(self, "interrupted", Async.run)
                self.busy = False
                self._finish_delayed_close()
                return
            reliability_metrics.accept_attempt(self, session, Async.run)
            if (getattr(self, "_preview_path", None) != str(path)
                    and hasattr(self, "_reset_ab_repeat")):
                self._reset_ab_repeat()
            # Publish the worker's discovery only for the confirmed attempt.
            # A new cast always performs fresh discovery; do not reuse a result
            # if subtitle settings changed while the worker was running.
            current_subtitle_config = tuple(
                tuple(value) if isinstance(value, list) else value
                for value in (self.cfg.get(key) for key in subtitle_config_keys)
            )
            self._subs_cache = (
                (str(path), resolved_subs)
                if subs_mode == "auto" and current_subtitle_config == subtitle_config
                else ("", None)
            )
            self.session = session
            self._sync_encoder_supervision(session)
            self.media = media
            self._update_embedded_choices(media)
            self._update_audio_choices(media)
            self.now_playing = str(path)
            self.menu_button.set_menu_model(self._build_menu())
            if str(path) in self.queue:
                self.selected_index = self.queue.index(str(path))
            self._finished_handled = False
            self.busy = False
            started = session.state.offset if session.state else offset
            if session.mode == "transcode":
                profile = cfg["audio"]
                gain = session.state.audio_gain_db if session.state else 0.0
                chain, hint = streamer.monitor_summary(
                    profile, gain, streamer.state_loudness(session.state))
                # Meter the chain the encoder really runs (compressor preset included).
                emitted = getattr(session, "audio_chain", None)
                if isinstance(emitted, list) and emitted:
                    chain = list(emitted)
                elif master_filters:
                    chain = chain + master_filters
                if master_filters:
                    hint += " · Manual master EQ"
            else:
                chain = []
                hint = ("DLNA progressive MP4"
                        if session.mode == "dlna" else "Original audio (direct play)")
                hint = streamer.music_hint_not_applied(hint, media, cfg)
            self._start_monitor(media.path, started, chain)
            self._set_levels_hint(hint)
            self.tracker.start(
                started, media.duration, True,
                rate=session.state.speed if session.state else 1.0,
            )
            self._add_recent(str(path))
            self._note_device_used()
            self._record_watch("start")
            self._set_now_playing_labels(media, session)
            # Keep the confirmed receiver title on every playback surface.
            title = self.np_title.get_text()
            # Refresh preview metadata.
            if self.preview is not None and media:
                info = streamer.media_summary(media)
                if media.size_label:
                    info += f" · {media.size_label}"
                self.preview.set_video(title, info)
            self.toast(f"Casting {title} to {device}")
            self._console(f"Casting {title} to {device} ({session.mode})")
            self._rebuild_queue()
            self._refresh_controls()
            self._poll_device()

        def failed(message):
            trace_stage("rejected")  # worker failure, not necessarily receiver refusal
            if attempt is not getattr(self, "_playback_attempt", None):
                if getattr(self, "_dlna_cancel", None) is cancel:
                    # Stop invalidates the attempt token but still owns this
                    # operation's busy state. Preserve an active predecessor
                    # when cancellation happened before receiver handoff.
                    if previous is not None and previous is self.session and previous.active():
                        self._dlna_cancel = None
                        self._cast_starting = False
                        self.busy = False
                        self._refresh_controls()
                    else:
                        self._cast_failed(message)
                return
            self._cast_feedback = {
                "receiver": device, "state": "cancelled" if cancel.is_set() else "failed",
                "message": "Playback preparation cancelled." if cancel.is_set() else message,
            }
            self._cast_starting = False
            self._dlna_cancel = None
            reliability_metrics.fail_attempt(self, Async.run)
            if self._closing:
                self.busy = False
                self._finish_delayed_close()
                return
            if lost_previous and previous is self.session:
                self.now_playing = None
                self.media = None
                self._rebuild_queue()
            # Preserve the prior session on preflight failure.
            if previous is not None and previous is self.session and previous.active():
                self.busy = False
                self.toast(f"Cast not started: {message}", error=True)
                self._console(f"Preflight/cast preparation failed: {message}")
                self._refresh_controls()
            else:
                self._cast_failed(message)

        self._cast_starting = True
        trace_stage("dispatched")
        Async.run(work, done=done, failed=failed, domain="cast_start")
        return None
