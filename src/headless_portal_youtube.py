"""Native YouTube queue operations on the serialized headless room owner."""
from __future__ import annotations

import guest_messages
import native_youtube
from cast_portal_queue import PortalQueueController
from portal_errors import PortalRequestError
from settings import explicit_link_kinds


class HeadlessYouTubeMixin:
    """Keep provider queue admission and official-player handoff together."""

    def youtube_queue_enabled(self) -> bool:
        return (not self._closing and self.queue_delivery_authorised
                and "youtube" in explicit_link_kinds(self.cfg, ("youtube",))
                and getattr(self.owner.bound_port(), "NATIVE_YOUTUBE", False) is True)

    def _queue_youtube(self, payload: dict) -> str:
        if not self.youtube_queue_enabled():
            raise PortalRequestError(409, "Select a compatible Cast TV and enable YouTube in room settings.")
        import link_acquisition
        try:
            source = link_acquisition.parse_link(payload.get("url"))
        except link_acquisition.LinkError as exc:
            raise PortalRequestError(exc.status, exc.message) from None
        if source.kind != "youtube":
            raise PortalRequestError(400, "Choose a single YouTube video.")
        item = native_youtube.item(source.identity)
        controller = PortalQueueController(self)
        if item not in self.queue:
            title = payload.get("title")
            title = (title.strip() if isinstance(title, str) and len(title) <= 120
                     and all(c.isprintable() for c in title) else "")
            controller._portal_note_display_name(item, title or "YouTube video")
            position, revision = controller._portal_next_position({
                "placement": "next", "queue_revision": controller._portal_observe_queue()})
            controller._portal_enqueue_contributed(item, controller._portal_contributor(payload),
                                                  "youtube", position=position, expected_revision=revision)
        if item not in self.queue:
            raise PortalRequestError(503, "The room could not accept this video. Retry shortly.")
        if self.on_queue_delivery is not None and not self.on_queue_delivery(item):
            raise PortalRequestError(503, "Queue recovery is not saved yet. Retry shortly.")
        return "Queued next for YouTube playback on the selected TV."

    def _portal_youtube_operation(self, operation: str, payload: dict, key) -> str:
        if key is None:
            raise PortalRequestError(401, guest_messages.ACCESS_REMOVED)
        if operation == "queue_youtube":
            return self._queue_youtube(payload)
        if operation != "youtube_watch":
            raise PortalRequestError(400, "Unsupported action")
        index = PortalQueueController(self)._portal_queue_index(payload.get("id"))
        video = native_youtube.video_id(self.queue[index])
        if video is None:
            raise PortalRequestError(404, "That YouTube video is no longer queued.")
        return native_youtube.watch_url(video)
