"""Portal operation routing and cast-now uploads for the headless portal host.

Split from ``headless_portal`` as a mixin; same methods, same ``self`` contract.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import guest_messages
from headless_portal_youtube import HeadlessYouTubeMixin
import portal_cast_upload
import portal_dispatch
import portal_host_ops
import portal_external_identify
import portal_host_receivers
import portal_sender_http
from cast_portal_queue import PortalQueueController, portal_queue_id, require_cast_target
from portal_errors import PortalRequestError
from settings import RoomSettings

TRANSPORT_OPERATIONS = frozenset({"play_pause", "stop", "seek", "volume", "mute"})


class HeadlessOpsMixin(HeadlessYouTubeMixin):
    """Operation dispatch, host settings and upload casting."""

    def dispatch(self, scheduler) -> Callable[[str, dict], object]:
        def run(operation: str, payload: dict) -> object:
            return portal_dispatch.dispatch(self, operation, payload, scheduler=scheduler)
        return run

    def _portal_upload_target(self) -> dict:
        view = self.owner.receiver_view()
        return portal_host_ops.upload_target(
            self.cfg, receiver=self.owner.snapshot()["receiver"] or "", host=view["host"],
            state=view["state"], has_info=view["has_info"], active=view["active"])

    def _resolve_mesh_source(self, media: str):
        """Worker-only resolution of an admitted queue identity, never an arbitrary URL."""
        import house_fetch
        from streamer import StreamPreparationError

        row = self._mesh_cast_sources.get(media)
        if row is None:
            return None
        mesh, key, suffix = row
        # A complete verified local copy always wins, including on retry/seek.
        if house_fetch.cached(mesh.cache_dir, key, suffix) is not None:
            return None
        if mesh is not getattr(self, "_mesh_library", None):
            raise StreamPreparationError("Mesh source changed; try again.", code="media.probe_failed")
        source = mesh.files.open_playback_source(key)
        if source is None:
            raise StreamPreparationError("Mesh source unavailable; retry after its copy is ready.",
                                         code="media.probe_failed")
        return source

    def _try_cast_mesh_now(self, payload: dict, contributor: str | None) -> str | None:
        """Accept eligible peer media without placing cache replication on the LOAD path."""
        import cast_first_paint
        import house_fetch
        import settings

        port = self.owner.bound_port()
        mesh = getattr(self, "_mesh_library", None)
        key = payload.get("key")
        if (not self.queue_delivery_authorised or not callable(getattr(port, "bind_mesh_source", None))
                or getattr(self.owner, "_spawn", None) is None or mesh is None
                or not isinstance(key, str) or not callable(getattr(getattr(mesh, "files", None),
                                                                   "open_playback_source", None))):
            return None
        # Whole-file music analysis and picture scans still require a complete copy.
        audio = settings.AudioSettings.from_config(self.cfg)
        picture = settings.PlaybackSettings.from_config(self.cfg)
        if audio.music_autogain or picture.auto_crop or picture.auto_deinterlace:
            return None
        source = mesh.remote_source(key)
        if source is None:
            return None
        suffix = str(source.get("suffix") or "").lower()
        if suffix not in {".mp4", ".m4v", ".mov", ".mkv", ".webm"}:
            return None
        try:
            path = str(house_fetch.cache_path(mesh.cache_dir, key, suffix))
        except house_fetch.FetchError:
            return None
        if not Path(path).is_absolute():
            return None
        pending = getattr(self, "_portal_fetching", set())
        if key in pending or len(pending) >= 8:
            return None
        require_cast_target(self, payload)
        if self.owner.bound_port() is not port:
            raise PortalRequestError(409, "The playback device changed. Confirm Play to Device again.")
        if self.now_playing == path:
            return "This item is already playing."
        live = set(self.queue)
        if self.now_playing:
            live.add(self.now_playing)
        self._mesh_cast_sources = {p: v for p, v in self._mesh_cast_sources.items() if p in live}
        if path not in self._mesh_cast_sources and len(self._mesh_cast_sources) >= 128:
            return None
        self._mesh_cast_sources[path] = (mesh, key, suffix)
        self._portal_queue_display_names = getattr(self, "_portal_queue_display_names", {})
        self._portal_queue_display_names[path] = source["title"]
        cast_first_paint.note(self, path, source.get("duration"))
        self._portal_enqueue_contributed(path, contributor, "library", position=0,
                                          expected_revision=self._portal_observe_queue())
        if path not in self.queue:
            self._mesh_cast_sources.pop(path, None)
            raise PortalRequestError(503, "The room could not accept this media. Retry shortly.")
        if self.queue.index(path) > 0:
            self._portal_queue_action("queue_move", {"id": portal_queue_id(path), "position": 0,
                                                     "queue_revision": self._portal_observe_queue()})
        reason = self._cast_path(Path(path), 0.0, expected_port=port)
        # Replication is a separate queue-only operation, even if the receiver
        # refuses preparation. Never replay a later completed copy automatically.
        copy_note = "Cache copy runs separately."
        try:
            self._portal_fetch_remote(key, contributor, payload.get("_portal_auth_key"),
                                      placement="append", reserved_path=path)
        except Exception:  # noqa: BLE001 - replication must not invalidate an accepted LOAD
            copy_note = "Cache copy could not be scheduled; playback is independent."
            self.toast(copy_note, error=True)
        if reason is not None:
            raise PortalRequestError(409, reason)
        return f"Mesh playback requested; waiting for the TV. {copy_note}"

    def _cast_upload(self, payload: dict) -> str:
        """A guest's upload, cast now: the desktop's ``portal_cast_upload`` (#3507).

        An upload that is still arriving starts early only on a receiver port that
        transcodes a growing file (#5510); a partial file is never direct-cast."""
        upload_id, early = payload.get("upload_id"), bool(payload.get("early"))
        if early and not getattr(self.owner.bound_port(), "GROWING_INPUTS", False):
            # Transient: the finished upload is cast when it completes.
            raise PortalRequestError(409, "Casting starts when the upload finishes.")
        self._upload_contributor = PortalQueueController(self)._portal_contributor(payload)
        casting = getattr(self, "_portal_cast_uploads", None) or {}
        for stale, (path, _started) in list(casting.items()):
            if path != self.now_playing:  # superseded or finished: nothing left to recover
                casting.pop(stale, None)
                self._early_cast_keys.pop(stale, None)
        if early and isinstance(upload_id, str):
            self._early_cast_keys[upload_id] = (payload.get("_portal_auth_key"), payload.get("name"))
        try:
            return portal_cast_upload.cast_upload(self, payload)
        except Exception:  # noqa: BLE001 - undo the early-cast bookkeeping, then re-raise
            if early:
                self._early_cast_keys.pop(upload_id, None)
            raise

    def _early_load_failed(self, media: str) -> None:
        """The receiver refused an early cast: cast the finished upload instead, once.

        Runs on the owner's load worker. Only a refusal reaches here; a cast that someone
        replaced is left alone. While the upload is still arriving its completion casts
        it (the receipt is released); a finished one is re-submitted here."""
        casting = getattr(self, "_portal_cast_uploads", None) or {}
        server = getattr(self._portal, "server", None)
        uploads = getattr(server, "uploads", None)
        for upload_id, (path, _started) in list(casting.items()):
            if path != media or casting.pop(upload_id, None) is None:
                continue
            key, name = self._early_cast_keys.pop(upload_id, (None, None))
            getattr(self, "_portal_accepted_uploads", set()).discard(upload_id)
            if uploads is None:
                continue
            uploads.mark_early_cast(upload_id, accepted=False)
            target = uploads.recovery_target(upload_id, path)
            if target:  # all bytes arrived and its completion was already answered
                try:
                    server.dispatch("cast_upload", {
                        "path": path, "name": name, "upload_id": upload_id, "early": False,
                        "cast_target": target, "_portal_source": "upload", "_portal_auth_key": key})
                except PortalRequestError:
                    pass  # reported through the room's last error and its recovery offer

    def set_selection(self, path: str) -> None:
        """Select a cast-now upload, adding it to Up Next for its guest if needed."""
        if path not in self.queue:
            PortalQueueController(self)._portal_enqueue_contributed(
                path, self._upload_contributor, "upload")
            if path not in self.queue:
                raise PortalRequestError(503, "The room could not accept this media. Retry shortly.")
        self.selected_index = self.queue.index(path)

    def _portal_handle(self, operation: str, payload: dict) -> object:
        if self._closing:
            raise PortalRequestError(503, "SmoothCast is shutting down")
        key = payload.get("_portal_auth_key")
        server = getattr(self._portal, "server", None)
        if key is not None and (server is None or not server.session_key_active(key)):
            raise PortalRequestError(401, guest_messages.ACCESS_REMOVED)
        if operation in {"queue_youtube", "youtube_watch"}:
            return self._portal_youtube_operation(operation, payload, key)
        if operation in {"settings_read", "settings_update", "room_rename"}:
            portal_host_ops.require_host(server, key, portal_host_ops.HOST_ONLY_SETTINGS)
            if operation == "settings_read":
                return portal_host_ops.settings_read(self.cfg)
            if operation == "room_rename":
                previous = RoomSettings.from_config(self.cfg).name
                renamed = portal_host_ops.room_rename(self.cfg, payload, save=self._save)
                if renamed["name"] == previous and getattr(server, "confirm_room_name", None) is not None:
                    # Retry an earlier unconfirmed write, even if the in-memory name is unchanged.
                    self._save(self.cfg)
                return renamed
            return portal_host_ops.settings_update(self.cfg, payload, save=self._save)
        if operation == "host_receivers":
            return portal_host_receivers.apply(self, payload)
        if operation == "music_autogain":
            return portal_host_ops.music_autogain(self.cfg, payload, save=self._save)
        if operation == "upload_target":
            return self._portal_upload_target()
        if operation in portal_external_identify.OPERATIONS:
            return portal_external_identify.apply(self.owner.external, self.cfg, operation, payload)
        if operation in portal_sender_http.OPERATIONS.values():
            return portal_sender_http.apply(self.owner.external, operation, payload)
        if operation == "cast_upload":
            return self._cast_upload(payload)
        if operation == "status":
            return self.status()
        if operation in TRANSPORT_OPERATIONS:
            return self._transport(operation, payload)
        if operation == "recover":  # the room page's one-click recovery (#3579, #3062)
            refused = self.owner.recover(payload.get("token"), closing=self._closing)
            if refused:
                raise PortalRequestError(409, refused)
            return "Recovery started; the dashboard will refresh with the TV or speaker's state."
        # A standalone test/embedding host may have no checkpoint. Production
        # installs bind the profile's durable writer before serving delivery.
        if operation == "queue_add" and not self.queue_delivery_authorised:
            raise PortalRequestError(503, "This node does not own the durable room queue.")
        handled = self._portal_queue_action(operation, payload)
        if operation == "queue_add" and self.on_queue_delivery is not None:
            path = str(self._portal_upload_path(payload))
            if not self.on_queue_delivery(path):
                raise PortalRequestError(503, "Media received; queue recovery is not saved yet. Retry shortly.")
        if handled is None:
            raise PortalRequestError(400, "Unsupported action")
        return handled
