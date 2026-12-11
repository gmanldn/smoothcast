"""Portal operation routing and cast-now uploads for the headless portal host.

Split from ``headless_portal`` as a mixin; same methods, same ``self`` contract.
"""
from __future__ import annotations

from collections.abc import Callable

import guest_messages
import portal_cast_upload
import portal_dispatch
import portal_host_ops
import portal_external_identify
import portal_host_receivers
import portal_sender_http
from cast_portal_queue import PortalQueueController
from portal_errors import PortalRequestError

TRANSPORT_OPERATIONS = frozenset({"play_pause", "stop", "seek", "volume", "mute"})


class HeadlessOpsMixin:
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

    def _cast_upload(self, payload: dict) -> str:
        """A guest's finished upload, cast now: the desktop's ``portal_cast_upload`` (#3507)."""
        if payload.get("early"):
            # No growing-file HLS here, and a partial file must never be direct-cast.
            # Transient: the finished upload is cast when it completes.
            raise PortalRequestError(409, "Casting starts when the upload finishes.")
        self._upload_contributor = PortalQueueController(self)._portal_contributor(payload)
        return portal_cast_upload.cast_upload(self, payload)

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
        if operation in {"settings_read", "settings_update", "room_rename"}:
            portal_host_ops.require_host(server, key, portal_host_ops.HOST_ONLY_SETTINGS)
            if operation == "settings_read":
                return portal_host_ops.settings_read(self.cfg)
            if operation == "room_rename":
                return portal_host_ops.room_rename(self.cfg, payload, save=self._save)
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
            return "Recovery started; the dashboard will refresh with receiver state."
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
