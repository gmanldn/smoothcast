"""Shared-room portal startup, dispatch and playback snapshot ownership (GTK-free)."""
from __future__ import annotations

import guest_messages
import time
from concurrent.futures import TimeoutError as FutureTimeoutError

import entry_name
import paths
import portal_command_ack
import lan_interfaces
from portal_errors import PortalRequestError
import portal_status
import portal_status_view
import portal_cast_upload
import portal_commands
import portal_dispatch
import portal_host_ops
import portal_uploads
import portal_service
import settings
import settings_catalog
import task_runtime
from config_persistence import save_config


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
            return True
        if address and not retry.ready():
            return True
        w._stop_portal()
        if not address:
            self._close_kept_uploads()
            _status_log("SmoothCast web GUI unavailable: no private LAN IPv4 address.")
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
            commands = portal_commands.CommandDispatcher(
                w._portal_apply_command, fence=fence, ack=self._command_ack())
            pin, w._portal_reuse_pin = getattr(w, "_portal_reuse_pin", None), None
            # An in-place restart carries the manager so an active early cast
            # keeps reading its growing upload (#4011).
            uploads = getattr(w, "_portal_kept_uploads", None)
            w._portal_kept_uploads = None
            if uploads is None:
                uploads = portal_uploads.UploadManager(
                    active_playback_path=lambda: w.now_playing)
            uploads.live_queue = lambda: list(w.queue)
            uploads.set_receiving(lambda event, path, title, size: (
                w._portal_queue_announce(path, title, size) if event == "add"
                else w._portal_queue_unannounce(path)))
            w._portal = portal.Portal(address, w._portal_dispatch, pin=pin,
                                         uploads=uploads,
                                         status_snapshot=snapshot.read,
                                         status_peek=snapshot.peek,
                                         commands=commands, fence=fence,
                                         pin_required=settings.PortalSettings.from_config(w.cfg).house_pin,
                                         preferred_port=settings.PortalSettings.from_config(w.cfg).port,
                                         link_sources=tuple(kind for kind in ("youtube", "magnet")
                                                            if w.cfg.get("portal_link_" + kind) is True))
            provider = getattr(w._portal.server, "link_readiness_provider", None)
            if provider is not None:
                import link_playback_feed
                provider.playback_state = link_playback_feed.PlaybackFeed(
                    lambda: getattr(w, "_stream_watchdog", None))
        except (OSError, portal.PortalError):
            retry.failed()
            self._close_kept_uploads()
            _status_log("SmoothCast web GUI unavailable: room server could not bind.")
            w._portal = None
            w._portal_ip = None
            return True
        import link_playback_feed
        import prefetch_loop
        feed = link_playback_feed.PlaybackFeed(lambda: getattr(w, "_stream_watchdog", None))
        service = portal_service.PortalService(lambda: w._portal, log=_status_log, prefetch_inputs={
            "playback": feed,
            "consent": lambda: prefetch_loop.host_consent(w.cfg),
            "next_source": lambda: prefetch_loop.next_remote_item(
                tuple(w.queue), w.now_playing, getattr(w, "_portal_queue_provenance", {}))})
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
        w._ensure_library_indexer()
        import cast_mesh
        cast_mesh.start(w, address)
        w._sync_portal_activity_timer()
        w._publish_portal_status()
        if w.queue:
            w._save_room_checkpoint()
        return True


    def _command_ack(self):
        """One durable ack per process: pending commands resolve uncertain once, at first start."""
        w = self.w
        ack = getattr(w, "_portal_command_ack", None)
        if ack is None:
            try:
                ack = w._portal_command_ack = portal_command_ack.open_acker(
                    str(paths.state_dir() / "command-journal.sqlite3"))
            except Exception:  # noqa: BLE001 - without a journal commands stay in-memory idempotent
                _status_log("SmoothCast command journal unavailable; commands are not durable.")
        return ack

    def _keep_uploads(self, current) -> None:
        """Detach the upload manager so an in-place restart does not cancel readers.

        ``Portal.stop`` closes ``server.uploads``, which cancels every growing-file
        reader, including one feeding an active early cast (#4011). Only a real
        shutdown, or a restart that builds no portal, closes it.
        """
        server = getattr(current, "server", None)
        uploads = getattr(server, "uploads", None)
        if uploads is None:
            return
        server.uploads = None
        self._close_kept_uploads()
        self.w._portal_kept_uploads = uploads

    def _close_kept_uploads(self) -> None:
        kept, self.w._portal_kept_uploads = getattr(self.w, "_portal_kept_uploads", None), None
        if kept is not None:
            try:
                kept.close()
            except Exception as exc:  # noqa: BLE001 - upload cleanup is best-effort and logged
                _status_log(f"SmoothCast upload shutdown failed: {type(exc).__name__}")

    def _stop_portal(self) -> None:
        w = self.w
        import cast_mesh
        import app_supervisor
        app_supervisor.release(w, "portal")   # deliberate stop: not a failure to recover
        cast_mesh.stop(w)
        entry, w._entry_name = getattr(w, "_entry_name", None), None
        current, w._portal = getattr(w, "_portal", None), None
        if getattr(w, "_closing", False):
            self._close_kept_uploads()
        else:
            self._keep_uploads(current)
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
        w.ui.peer_links([], available=False, status="Peer discovery stopped")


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
        if operation == "settings_shared_read":
            return portal_host_ops.settings_shared_read(w.cfg)
        if operation in {"settings_read", "settings_update"}:
            current = getattr(w, "_portal", None)
            guest_keys = portal_host_ops.authorise_settings(
                getattr(current, "server", None), session_key, operation, payload)
            if operation == "settings_read":
                return portal_host_ops.settings_read(w.cfg)
            sound = settings_catalog.audio_revision(w.cfg)
            result = portal_host_ops.settings_update(
                w.cfg, payload, save=save_config,
                effects=w.settings_effects)
            service = getattr(w, "_portal_service", None)
            if service is not None:
                service.prefetch_sync()  # the host setting may have changed
            if settings_catalog.audio_revision(w.cfg) != sound:
                w._publish_portal_status()  # a sound change only, as in headless_portal_ops (#10336)
            if guest_keys is not None:
                return {k: v for k, v in result.items() if k in guest_keys}
            return result
        if operation == "upload_target":
            return w._portal_upload_target()
        if operation == "music_autogain":
            value = payload.get("value")
            if type(value) is not bool:
                raise PortalRequestError(400, "Music autogain must be on or off")
            return w._portal_apply_music_autogain(value)
        if operation == "command":
            return portal_cast_upload.command(w, payload)
        if operation == "status":
            return portal_status_view.build(w, title=w.np_title.get_text())
        handled = w._portal_queue_action(operation, payload)
        if handled is not None:
            return handled
        if operation == "cast_upload":
            return portal_cast_upload.cast_upload(w, payload)
        raise PortalRequestError(400, "Unsupported action")
