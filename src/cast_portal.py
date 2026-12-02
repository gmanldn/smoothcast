"""Shared-room portal startup, GTK dispatch and playback snapshot ownership."""
from __future__ import annotations

import guest_messages
import os
import pathlib
import time
from typing import Any
from concurrent.futures import TimeoutError as FutureTimeoutError

import action_state
import castctl
import entry_name
import state_labels
import lan_interfaces
from portal_errors import PortalRequestError
import portal_status
import recovery_view
import portal_commands
import portal_dispatch
import portal_picture
import portal_service
import portal_tracks
import portal_track_choices
import settings
import settings_catalog
import peer_discovery_ui
import network_activity
import task_runtime
from cast_widgets import save_config
from gi.repository import GLib


def _status_log(message: str) -> None:
    """Write an optional console message without breaking service callbacks."""
    try:
        print(message, flush=True)
    except BrokenPipeError:
        # A GUI can outlive the terminal that launched it. Console output must
        # never abort portal startup, recovery, or shutdown in that case.
        pass


def _prepare_room_search(window, current) -> None:
    """Qualify bundled tools asynchronously and publish into this room only."""
    if os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        return
    server = current.server
    provider = getattr(server, "link_readiness_provider", None)
    if provider is None or not provider.kinds:
        return
    import link_acquisition
    import link_setup

    def publish() -> bool:
        if (window._closing or window._portal is not current
                or server.stopping.is_set()):
            return False
        if server.link_jobs is None and (provider.search_available()
                                        or provider.magnet_search_available()
                                        or any(provider.capabilities().values())):
            def deliver(owner, path):
                server.dispatch("queue_add", {"path": str(path), "name": path.name,
                                             "_portal_source": "link",
                                             "_portal_auth_key": owner})
            server.link_jobs = link_acquisition.LinkJobs(
                server.uploads.root / "link-acquisitions", provider, deliver,
                server.session_key_active)
        return False

    def prepare(scope):
        try:
            _ok, message = link_setup.prepare_room(provider)
            _status_log("SmoothCast external search: " + message)
        except Exception as exc:  # noqa: BLE001 - search cannot block the room
            _status_log("SmoothCast external search setup failed: " + type(exc).__name__)
        if not scope.cancelled:
            GLib.idle_add(publish)

    current._runtime.spawn_daemon("room-search-qualification", current._server_scope, prepare)


class PortalController:
    """Composition replacement for PortalMixin (#691); all state stays on the window."""

    def __init__(self, window) -> None:
        self.w = window

    def _refresh_portal(self) -> bool:
        """Keep the small authenticated dashboard bound to the current LAN IP."""
        w = self.w
        if w._closing:
            return False
        address = lan_interfaces.select_private_lan_ip()
        service = getattr(w, "_portal_service", None)
        if (address == w._portal_ip and w._portal is not None and service is not None
                and service.healthy()):
            return True
        retry = getattr(w, "_portal_restart_backoff", None)
        if retry is None:
            retry = w._portal_restart_backoff = portal_service.RestartBackoff()
        if service is not None and not service.healthy():
            w._stop_portal()
            retry.failed()
            if hasattr(w, "portal_status_label"):
                w.portal_status_label.set_text(
                    "The web room is recovering; an active cast is left running."
                )
            return True
        if address and not retry.ready():
            return True
        w._stop_portal()
        if not address:
            _status_log("SmoothCast web GUI unavailable: no private LAN IPv4 address.")
            w.portal_status_label.set_text("LAN portal unavailable: no private IPv4 address found.")
            w._set_room_join_link(None, "Room unavailable — connect to a private LAN")
            return True
        import portal

        try:
            snapshot = getattr(w, "_portal_status", None)
            if snapshot is None:
                snapshot = w._portal_status = portal_status.PublishedStatus()
            w._publish_portal_status()
            fence = getattr(w, "_portal_fence", None)
            if fence is None:
                fence = w._portal_fence = portal_commands.CommandFence(
                    generation=lambda: (w.now_playing, id(w.session)),
                    owner=w._device)
            commands = portal_commands.CommandDispatcher(w._portal_apply_command, fence=fence)
            pin, w._portal_reuse_pin = getattr(w, "_portal_reuse_pin", None), None
            w._portal = portal.Portal(address, w._portal_dispatch, pin=pin,
                                         status_snapshot=snapshot.read,
                                         status_peek=snapshot.peek,
                                         commands=commands, fence=fence,
                                         pin_required=settings.PortalSettings.from_config(w.cfg).house_pin,
                                         preferred_port=settings.PortalSettings.from_config(w.cfg).port,
                                         link_sources=tuple(kind for kind in ("youtube", "magnet")
                                                            if w.cfg.get("portal_link_" + kind) is True))
        except (OSError, portal.PortalError):
            retry.failed()
            _status_log("SmoothCast web GUI unavailable: room server could not bind.")
            w._portal = None
            w._portal_ip = None
            w.portal_status_label.set_text(
                "Could not start the shared room. Check the network connection and room settings."
            )
            w._set_room_join_link(None, "Room unavailable — check network settings")
            return True
        service = portal_service.PortalService(lambda: w._portal)
        service.start()
        w._portal_service = service
        _prepare_room_search(w, w._portal)
        retry.recovered()
        _status_log(f"SmoothCast web GUI: {w._portal.url}")
        entry = entry_name.EntryName(address, w._portal.port)
        entry.apply(True)
        w._entry_name = entry
        w._portal.attach_entry(entry)
        join_url = w._portal.join_url()
        if join_url != w._portal.url:
            _status_log(f"SmoothCast room link: {join_url}")
        w._portal_qr_url = join_url
        w._portal_ip = address
        old_port = settings.PortalSettings.from_config(w.cfg).port
        if old_port != w._portal.port:
            w.cfg["portal_port"] = w._portal.port
            save_config(w.cfg)
        w._portal_cast_uploads = {}
        w._portal_cast_retried = set()
        w.portal_url_label.set_text(join_url)
        w._set_room_join_link(join_url)
        w.portal_copy_button.set_sensitive(True)
        w.portal_pin_label.set_text(
            w._portal.pin if w._portal.server.pin_required else "Not required")
        w._ensure_library_indexer()
        if w._portal.port_fallback:
            w.portal_status_label.set_text(
                f"Previous room port {old_port} was in use. New link: {join_url}"
            )
        else:
            w.portal_status_label.set_text("Listening on your local network")
        w._show_portal_qr(join_url)
        import cast_mesh
        cast_mesh.start(w, address)
        w._sync_portal_activity_timer()
        w._publish_portal_status()
        if w.queue:
            w._save_room_checkpoint()
        return True


    def _stop_portal(self) -> None:
        w = self.w
        import cast_mesh
        cast_mesh.stop(w)
        entry, w._entry_name = getattr(w, "_entry_name", None), None
        current, w._portal = getattr(w, "_portal", None), None
        goodbye = None
        deadline = 0.0
        if entry is not None:
            if current is not None and getattr(w, "_closing", False):
                def close_entry():
                    try:
                        entry.close()
                    except Exception as exc:  # noqa: BLE001 - entry-name shutdown is best-effort and logged
                        _status_log(f"SmoothCast entry-name shutdown failed: {type(exc).__name__}")

                deadline = time.monotonic() + 0.3
                runtime = task_runtime.shared()
                scope = runtime.scope(deadline=0.3)
                w._entry_close_scope = scope
                goodbye = runtime.submit("network", scope, lambda _scope: close_entry())
                if goodbye is None:
                    _status_log("SmoothCast entry-name shutdown could not start")
            else:
                entry.close()
        w._portal_ip = None
        w._portal_qr_url = None
        timer = getattr(w, "_portal_activity_timer", None)
        if timer is not None:
            try:
                GLib.source_remove(timer)
            except (ValueError, TypeError):
                pass
            w._portal_activity_timer = None
        w._portal_activity_period = None
        try:
            service, w._portal_service = getattr(w, "_portal_service", None), None
            if service is not None or current is not None:
                from supervisor import bounded

                stop = service.stop if service is not None else current.stop
                finished, error = bounded(stop, 3.0, name="stop-portal")
                if error is not None:
                    _status_log(f"SmoothCast portal shutdown failed: {type(error).__name__}")
                elif not finished:
                    _status_log("SmoothCast portal shutdown timed out after 3 seconds")
        finally:
            if goodbye is not None:
                try:
                    goodbye.result(timeout=max(0.0, deadline - time.monotonic()))
                except FutureTimeoutError:
                    _status_log("SmoothCast entry-name shutdown timed out")
        if hasattr(w, "portal_url_label"):
            w.portal_status_label.set_text("Portal stopped")
            w.portal_copy_button.set_sensitive(False)
            w._show_portal_qr(None)
            w.portal_url_label.set_text("—")
            w._set_room_join_link(None, "Room stopped")
            w.portal_pin_label.set_text("—")
        if hasattr(w, "portal_activity_label"):
            w.portal_activity_label.set_text("No client activity")
        peer_discovery_ui.refresh_peer_links(
            w, [], available=False, status="Peer discovery stopped")


    def _portal_dispatch(self, operation: str, payload: dict) -> object:
        return portal_dispatch.dispatch(self.w, operation, payload)


    def _portal_handle(self, operation: str, payload: dict) -> object:
        w = self.w
        if w._closing:
            raise PortalRequestError(503, "SmoothCast is shutting down")
        session_key = payload.get("_portal_auth_key")
        if session_key is not None:
            current = getattr(w, "_portal", None)
            if current is None or not current.server.session_key_active(session_key):
                raise PortalRequestError(401, guest_messages.ACCESS_REMOVED)
        if operation == "room_rename":
            current = getattr(w, "_portal", None)
            if (current is None or session_key is None
                    or not current.server.session_key_is_host(session_key)):
                raise PortalRequestError(403, "Only the host computer can rename this room")
            from portal_room import clean_room_name
            name = clean_room_name(payload.get("name"))
            w._rename_portal_room(name)
            return {"name": name}
        if operation in {"settings_read", "settings_update"}:
            owner: Any = w  # the window supplies this mixin's GTK owner fields
            current = getattr(w, "_portal", None)
            if (current is None or session_key is None
                    or not current.server.session_key_is_host(session_key)):
                raise PortalRequestError(403, "Only the host computer can change these settings")
            if operation == "settings_read":
                return settings_catalog.host_setting_values(owner.cfg)
            try:
                key, value = settings_catalog.validate_host_setting(
                    payload.get("key"), payload.get("value"))
            except settings_catalog.HostSettingError as exc:
                raise PortalRequestError(400, exc.message) from exc
            owner.cfg[key] = value
            if key == "color_scheme":
                # Selecting a fixed scheme ends time-of-day switching just as
                # it does in desktop Preferences.
                owner.cfg["auto_theme"] = False
                owner.app.scheme_action.set_state(GLib.Variant("s", value))
                owner._apply_color_scheme()
            elif key == "auto_theme":
                owner._apply_color_scheme()
            elif key == "accent":
                owner.app.apply_accent(value)
            elif key == "density":
                owner.app.apply_density(value)
                owner._refresh_responsive_layout()
            owner._sync_host_setting_widgets(key, value)
            save_config(owner.cfg)
            preferences = getattr(w, "_preferences_window", None)
            if preferences is not None:
                preferences.sync_from_owner()
            return settings_catalog.host_setting_values(owner.cfg)
        if operation == "upload_target":
            return w._portal_upload_target()
        if operation == "music_autogain":
            value = payload.get("value")
            if type(value) is not bool:
                raise PortalRequestError(400, "Music autogain must be on or off")
            return w._portal_apply_music_autogain(value)
        if operation == "command":
            envelope = payload.get("envelope")
            fence = getattr(w, "_portal_fence", None)
            if not isinstance(envelope, portal_commands.MutationEnvelope) or fence is None:
                raise PortalRequestError(400, "Invalid command envelope")
            return portal_commands.run_mutation(w, fence, envelope)
        if operation == "status":
            position, duration = w._portal_timing()
            title = w.np_title.get_text()
            if not title and w.now_playing:
                title = pathlib.Path(w.now_playing).name
            queue = w._portal_queue_status()
            volume = castctl.volume_percent(w.device_info)
            active = bool(w.session is not None or w.external)
            can_seek = bool(active and w.session is not None and not w.busy
                            and not w.external and w.tracker.known)
            feedback = getattr(w, "_cast_feedback", None)
            media = getattr(w, "media", None) if active and not w.external else None
            session_state = getattr(w.session, "state", None) if w.session is not None else None
            media_matches = bool(media is not None and session_state is not None
                                 and str(getattr(media, "path", "")) == session_state.file)
            fence = getattr(w, "_portal_fence", None)
            track_generation = fence.snapshot()[0] if fence is not None else ""
            media_key = str(getattr(media, "path", "")) if media is not None else ""
            raw_audio_tracks = portal_tracks.audio_tracks(media, media_matches)
            can_select_audio_track = bool(
                raw_audio_tracks and action_state.can_select_audio_track(
                    w.session, w.external, w.busy, media))
            raw_subtitle_tracks = portal_tracks.subtitle_tracks(media, media_matches)
            can_select_subtitle_track = bool(
                raw_subtitle_tracks and action_state.can_select_subtitle_track(
                    w.session, w.external, w.busy, media))
            track_set = portal_track_choices.choices(
                media, media_matches, media_key=media_key, generation=track_generation,
                audio_selected=(getattr(session_state, "audio_track_index", -1)
                                if session_state is not None else -1),
                subtitle_selected=(getattr(session_state, "embedded_subtitle_index", -1)
                                   if session_state is not None else -1))
            picture, picture_bounds, can_adjust_picture = portal_picture.picture_state(
                w, media, media_matches)
            kind = ("video" if getattr(media, "has_video", False) else
                    "audio" if getattr(media, "is_audio_only", False) else "")
            can_delay_subtitles, can_toggle_subtitles = portal_commands.subtitle_capabilities(w)
            can_adjust_audio_delay, _audio_delay_ms = portal_commands.audio_sync_capabilities(w)
            state = {
                "can_adjust_audio_delay": can_adjust_audio_delay,
                "can_delay_subtitles": can_delay_subtitles,
                "can_toggle_subtitles": can_toggle_subtitles,
                "cast_feedback": feedback if feedback and feedback.get("receiver") == w._device() else None,
                "title": title, "receiver": w._device(), "state": w.device_state,
                "state_label": state_labels.present(w.device_state).label,
                "state_short": state_labels.present(w.device_state).short,
                "state_description": state_labels.present(w.device_state).accessible,
                "state_icon": state_labels.present(w.device_state).icon,
                "position": position, "duration": duration, "media_kind": kind,
                # Source seconds per wall second. The tracker is authoritative,
                # not HLS segment timestamps or a browser-side playback guess.
                "rate": (w.tracker.rate
                         if 0.05 <= w.tracker.rate <= 4.0 else 1.0),
                "volume": volume,
                "queue": queue, "queue_total": len(w.queue),
                "queue_revision": w._portal_observe_queue(),
                "library_copies": w._portal_copy_status(),
                "active": active, "busy": bool(w.busy),
                "recovery": recovery_view.view(
                    getattr(getattr(w, "_stream_watchdog", None), "status", lambda: None)()),
                "preparing": bool(w.busy and getattr(w, "_dlna_cancel", None) is not None),
                "can_stop": action_state.can_stop(
                    w.device_state, w.session, w.external, None,
                    w.busy, getattr(w, "_dlna_cancel", None),
                    restart_pending=getattr(w, "_restart_token", None) is not None),
                "can_play_pause": active and action_state.can_play_pause(
                    w.device_state, w.session, w.external, None, w.busy),
                "can_seek": can_seek,
                "audio_tracks": track_set["audio"],
                "selected_audio_track": next((t["id"] for t in track_set["audio"] if t["selected"]), "off"),
                "can_select_audio_track": can_select_audio_track,
                "subtitle_tracks": track_set["subtitle"],
                "selected_subtitle_track": next((t["id"] for t in track_set["subtitle"] if t["selected"]), "off"),
                "can_select_subtitle_track": can_select_subtitle_track,
                "picture": picture,
                "picture_bounds": picture_bounds,
                "can_adjust_picture": can_adjust_picture,
                "music_autogain": settings.AudioSettings.from_config(w.cfg).music_autogain,
                "accent": settings.AppearanceSettings.from_config(w.cfg).accent,
                "network_activity": network_activity.portal_entries(
                    getattr(w, "_network_activity_entries", []),
                    w._device_host(w._device()),
                    getattr(w, "_network_activity_updated", None),
                ),
            }
            fence = getattr(w, "_portal_fence", None)
            if fence is not None:
                state["session_id"], state["revision"], _owner = fence.snapshot()
            return state
        handled = w._portal_queue_action(operation, payload)
        if handled is not None:
            return handled
        if operation == "cast_upload":
            upload_id = payload.get("upload_id")
            early = bool(payload.get("early"))
            accepted_uploads = getattr(w, "_portal_accepted_uploads", None)
            if accepted_uploads is None:
                accepted_uploads = w._portal_accepted_uploads = set()
            if upload_id in accepted_uploads:
                return "Cast request already submitted. Check Now Playing for receiver status."
            target = payload.get("cast_target")
            if target is not None and w._portal_upload_target()["target_id"] != target:
                raise PortalRequestError(409, "Casting target changed. The upload has not been sent to another receiver.")
            path = w._portal_upload_path(payload)
            if w.busy:
                raise PortalRequestError(409, "SmoothCast is finishing another command")
            # A rejected request or duplicate contribution must not rename media.
            if str(path) not in w.queue and str(path) != w.now_playing:
                w._portal_note_display_name(path, payload.get("name"))
            if upload_id:
                accepted_uploads.add(upload_id)
                if early:
                    # Tracked only until it is confirmed playing or declared
                    # stale; a failed early cast is discarded so the finished
                    # file is cast instead.
                    casting = getattr(w, "_portal_cast_uploads", None)
                    if casting is None:
                        casting = w._portal_cast_uploads = {}
                    casting[upload_id] = (str(path), time.monotonic())
            try:
                w.set_selection(str(path))
                # Explicit Cast Now is a priority queue operation, not an append.
                # Resolve by stable ID and use the same revision-fenced mutation
                # as browser queue edits so GTK and web retain the same order.
                if str(path) in w.queue and w.queue.index(str(path)) > 0:
                    from cast_portal_queue import portal_queue_id
                    w._portal_queue_action("queue_move", {
                        "id": portal_queue_id(str(path)), "position": 0,
                        "queue_revision": w._portal_observe_queue(),
                    })
                # A partial file must not be direct-cast (catt would stream a
                # truncated file); force the growing-file HLS transcode instead.
                w._portal_early = early
                reason = w._cast_path(path, 0)
                if reason is not None:
                    raise PortalRequestError(409, reason)
            except Exception:  # noqa: BLE001 - a failed submission is not an accepted cast; undo dedupe then re-raise
                # A failed synchronous submission is not an accepted cast.
                # Otherwise the same upload ID is silently ignored on retry.
                if upload_id:
                    accepted_uploads.discard(upload_id)
                    getattr(w, "_portal_cast_uploads", {}).pop(upload_id, None)
                raise
            finally:
                w._portal_early = False
            return "Cast request submitted; receiver confirmation is pending."
        raise PortalRequestError(400, "Unsupported action")
