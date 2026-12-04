"""Shared-room portal startup, GTK dispatch and playback snapshot ownership."""
from __future__ import annotations

import guest_messages
import time
from concurrent.futures import TimeoutError as FutureTimeoutError

import entry_name
import lan_interfaces
from portal_errors import PortalRequestError
import portal_status
import portal_status_view
import portal_commands
import portal_dispatch
import portal_host_ops
import portal_uploads
import portal_service
import settings
import peer_discovery_ui
import task_runtime
from config_persistence import save_config


class _WindowSettingsEffects:
    """Desktop adapter: apply a web host setting to the live GTK window (#2007)."""

    def __init__(self, window) -> None:
        self.w = window

    def color_scheme(self, value: object) -> None:
        from gi.repository import GLib  # desktop app only
        self.w.app.scheme_action.set_state(GLib.Variant("s", value))
        self.w._apply_color_scheme()

    def auto_theme(self) -> None:
        self.w._apply_color_scheme()

    def accent(self, value: object) -> None:
        self.w.app.apply_accent(value)

    def density(self, value: object) -> None:
        self.w.app.apply_density(value)
        self.w._refresh_responsive_layout()

    def widget(self, key: str, value: object) -> None:
        self.w._sync_host_setting_widgets(key, value)

    def saved(self) -> None:
        preferences = getattr(self.w, "_preferences_window", None)
        if preferences is not None:
            preferences.sync_from_owner()


def _status_log(message: str) -> None:
    """Write an optional console message without breaking service callbacks."""
    try:
        print(message, flush=True)
    except BrokenPipeError:
        # A GUI can outlive the terminal that launched it. Console output must
        # never abort portal startup, recovery, or shutdown in that case.
        pass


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
            uploads = portal_uploads.UploadManager(
                active_playback_path=lambda: w.now_playing)
            w._portal = portal.Portal(address, w._portal_dispatch, pin=pin,
                                         uploads=uploads,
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
        service = portal_service.PortalService(lambda: w._portal, log=_status_log)
        service.start()
        w._portal_service = service
        import app_supervisor
        app_supervisor.adopt(w, "portal", service)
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
        import app_supervisor
        app_supervisor.release(w, "portal")   # deliberate stop: not a failure to recover
        cast_mesh.stop(w)
        entry, w._entry_name = getattr(w, "_entry_name", None), None
        current, w._portal = getattr(w, "_portal", None), None
        goodbye = None
        scope = None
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
                # No wall-clock deadline: submit() returns None for a cancelled
                # scope, which would silently drop the goodbye on a busy runtime.
                scope = runtime.scope()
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
                import owner_loop  # the state owner's timers (#2007)
                owner_loop.source_remove(timer)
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
            if scope is not None:
                scope.cancel()
        if hasattr(w, "portal_url_label"):
            w.portal_status_label.set_text("Portal stopped")
            w.portal_copy_button.set_sensitive(False)
            w._show_portal_qr(None)
            w.portal_url_label.set_text("—")
            w._set_room_join_link(None, "Room stopped")
            w.portal_pin_label.set_text("—")
        if hasattr(w, "portal_activity_label"):
            w.portal_activity_label.set_text("No client activity")
        sink = getattr(w, "ui", None)  # a headless host reports through its UiSink
        if sink is not None:
            sink.peer_links([], available=False, status="Peer discovery stopped")
        else:
            peer_discovery_ui.refresh_peer_links(
                w, [], available=False, status="Peer discovery stopped")


    def _portal_dispatch(self, operation: str, payload: dict) -> object:
        if operation == "host_receivers":
            import portal_host_receivers
            return portal_host_receivers.dispatch(self.w, payload)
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
            portal_host_ops.require_host(
                getattr(getattr(w, "_portal", None), "server", None), session_key,
                portal_host_ops.HOST_ONLY_RENAME)
            from portal_room import clean_room_name
            name = clean_room_name(payload.get("name"))
            w._rename_portal_room(name)
            return {"name": name}
        if operation in {"settings_read", "settings_update"}:
            current = getattr(w, "_portal", None)
            portal_host_ops.require_host(
                getattr(current, "server", None), session_key, portal_host_ops.HOST_ONLY_SETTINGS)
            if operation == "settings_read":
                return portal_host_ops.settings_read(w.cfg)
            return portal_host_ops.settings_update(
                w.cfg, payload, save=save_config,
                effects=getattr(w, "settings_effects", None) or _WindowSettingsEffects(w))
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
            return portal_status_view.build(w, title=w.np_title.get_text())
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
