"""Portal operation routing and cast-now uploads for the headless portal host.

Split from ``headless_portal`` as a mixin; same methods, same ``self`` contract.
"""
from __future__ import annotations

from collections.abc import Callable

import error_log
import guest_messages
from headless_mesh_cast import HeadlessMeshCastMixin
from headless_portal_subtitles import SUBTITLE_OPERATIONS, HeadlessSubtitlesMixin
from headless_portal_youtube import HeadlessYouTubeMixin
from headless_takeover import Caster
from headless_portal_transport import NO_RECEIVER_REASON, OWNER_LOAD_WAIT, STILL_STARTING
import portal_cast_upload
import portal_dispatch
import portal_host_ops
import portal_external_identify
import portal_host_receivers
import portal_sender_http
import portal_transcript
import settings_catalog
import task_runtime
from cast_portal_queue import PortalQueueController
from portal_errors import PortalRequestError
from settings import RoomSettings

# A press that should start something on the TV: when it is refused, the log says why (#10650).
CAST_OPERATIONS = frozenset({"queue_play", "play_key", "cast_upload", "queue_youtube", "next", "previous", "recover"})
TV_APPS_STARTING = "SmoothCast is starting to answer Jellyfin apps."    # the lane may be busy for a while
TRANSPORT_OPERATIONS = frozenset({"play_pause", "stop", "seek", "volume", "mute", "subtitle_toggle"})


class HeadlessOpsMixin(HeadlessMeshCastMixin, HeadlessSubtitlesMixin, HeadlessYouTubeMixin):
    """Operation dispatch, host settings and upload casting."""

    def dispatch(self, scheduler) -> Callable[[str, dict], object]:
        def run(operation: str, payload: dict) -> object:
            # Guest polls read beside the owner queue. The first one, before the engine
            # exists, still queues so only the owner thread ever constructs it.
            if (operation == "transcript" and payload.get("op") in portal_transcript.READS
                    and payload.get("_portal_host") is False and not self._closing
                    and getattr(self, "_speech", None) is not None):
                return portal_transcript.follow(self, payload)
            return portal_dispatch.dispatch(self, operation, payload, scheduler=scheduler)
        return run

    def _portal_upload_target(self) -> dict:
        view = self.owner.receiver_view()
        target = portal_host_ops.upload_target(
            self.cfg, receiver=self.owner.snapshot()["receiver"] or "", host=view["host"],
            state=view["state"], has_info=view["has_info"], active=view["active"])
        # The identity stays bound to the address; the confirmation names the TV.
        return {**target, "receiver": self.receivers.display_name()}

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
        it (the receipt is released); a finished one is re-submitted here. Neither happens
        once the takeover gave the TV to another person's cast (#9160): the receipt is kept
        and the refused caster casts again by hand (or with Try again, when offered)."""
        casting = getattr(self, "_portal_cast_uploads", None) or {}
        server = getattr(self._portal, "server", None)
        uploads = getattr(server, "uploads", None)
        for upload_id, (path, _started) in list(casting.items()):
            if path != media or casting.pop(upload_id, None) is None:
                continue
            key, name = self._early_cast_keys.pop(upload_id, (None, None))
            # Someone else has the TV, or a dead TV refused their return as well.
            taken = self.now_playing not in (None, media) or self.owner.takeover_returned()
            if not taken:
                getattr(self, "_portal_accepted_uploads", set()).discard(upload_id)
            if uploads is None:
                continue
            uploads.mark_early_cast(upload_id, accepted=False)
            if taken:
                continue
            target = uploads.recovery_target(upload_id, path)
            if target:  # all bytes arrived and its completion was already answered
                try:
                    server.dispatch("cast_upload", {
                        "path": path, "name": name, "upload_id": upload_id, "early": False,
                        "cast_target": target, "_portal_source": "upload", "_portal_auth_key": key})
                except PortalRequestError:
                    pass  # reported through the room's last error and its recovery offer

    def _ab_repeat(self, op: object) -> str:
        """Mark or clear the A-B loop (#9611); the same fenced room route as Seek."""
        if op not in ("mark_a", "mark_b", "clear"):
            raise PortalRequestError(400, "A–B loop requires mark_a, mark_b or clear")
        reply = self.owner.handle("ab_repeat", {"op": op}, load_wait=OWNER_LOAD_WAIT)
        self._publish_portal_status()
        if reply.get("accepted"):
            return reply["message"]
        reason = reply.get("reason")
        raise PortalRequestError(409, reply.get("message") or (
            STILL_STARTING if reason == "loading"
            else NO_RECEIVER_REASON if reason == "no_receiver_owner"
            else "This stream cannot be looped from SmoothCast" if reason == "not_seekable"
            else "There is nothing playing"))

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
        if key is not None:
            name = PortalQueueController(self)._portal_contributor(payload)
            self._casting.caster = Caster(key, name or "Guest")
        try:
            return self._portal_route(operation, payload, server, key)
        except PortalRequestError as exc:
            if operation in CAST_OPERATIONS:
                error_log.log(f"Cast refused ({operation}, {exc.status}): {exc.message}")
            raise
        finally:
            self._casting.caster = None

    def _cast_path_as(self, key: object, path, start: float) -> str | None:
        """Cast for the person who asked, not the one whose request delivered the file (#10638)."""
        name = PortalQueueController(self)._portal_contributor({"_portal_auth_key": key})
        previous = getattr(self._casting, "caster", None)
        self._casting.caster = Caster(key, name or "Guest")
        try:
            return self._cast_path(path, start)
        finally:
            self._casting.caster = previous

    def _portal_route(self, operation: str, payload: dict, server, key) -> object:
        if operation in {"queue_youtube", "youtube_watch"}:
            return self._portal_youtube_operation(operation, payload, key)
        if operation == "settings_shared_read":
            return portal_host_ops.settings_shared_read(self.cfg)
        if operation in {"settings_read", "settings_update", "room_rename"}:
            guest_keys = portal_host_ops.authorise_settings(server, key, operation, payload)
            if operation == "settings_read":
                return portal_host_ops.settings_read(self.cfg)
            if operation == "room_rename":
                previous = RoomSettings.from_config(self.cfg).name
                renamed = portal_host_ops.room_rename(self.cfg, payload, save=self._save)
                if renamed["name"] == previous and getattr(server, "confirm_room_name", None) is not None:
                    # Retry an earlier unconfirmed write, even if the in-memory name is unchanged.
                    self._save(self.cfg)
                return renamed
            sound = settings_catalog.audio_revision(self.cfg)
            values = portal_host_ops.settings_update(self.cfg, payload, save=self._save)
            if payload.get("key") in ("keep_transcripts", "transcribe_unasked"):  # no project changes these
                portal_transcript.watch(self)
            if payload.get("key") == "tv_apps" and self._follow_tv_apps is not None:
                if payload.get("value") is True and server.tv_apps is None:
                    server.tv_apps_trouble = TV_APPS_STARTING
                runtime = task_runtime.shared()     # it opens a port and a database: not on this thread
                runtime.submit("disk", runtime.scope(deadline=600.0), lambda _scope: self._follow_tv_apps())
            self.owner.audio_settings_changed()
            # Other open pages learn of a sound change now (#10336). Any other save is not announced:
            # an early status would tell guests that the host had just changed something.
            if settings_catalog.audio_revision(self.cfg) != sound:
                self._publish_portal_status()
            return values if guest_keys is None else {k: v for k, v in values.items() if k in guest_keys}
        if operation == "host_receivers":
            return portal_host_receivers.apply(self, payload)
        if operation == "music_autogain":
            message = portal_host_ops.music_autogain(self.cfg, payload, save=self._save)
            self.owner.audio_settings_changed()
            return message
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
        if operation == "transcript":
            return portal_transcript.apply(self, payload)
        if operation == "subtitle_open":
            import subtitle_open  # first use: not at daemon import (import budget)
            return subtitle_open.apply(self, payload)
        if operation in SUBTITLE_OPERATIONS:
            return self._subtitle_command(operation, payload)
        if operation == "ab_repeat":
            return self._ab_repeat(payload.get("op"))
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
