"""Transport commands (play/pause, stop, seek, volume, mute) for the headless portal host.

Split from ``headless_portal`` as a mixin; portal and MPRIS share ``_transport``.
"""
from __future__ import annotations

from guest_messages import GUEST_VOLUME_LIMITED
from portal_errors import PortalRequestError
import volume_ceiling

NO_RECEIVER_REASON = "No receiver is attached to SmoothCast yet. Ask the host to select a TV or speaker."
# These commands run on the room owner thread and a request is answered busy after 4 s. Waiting
# longer than that for a film that is still starting only freezes the room for everyone
# else, so the command is refused in words while there is still time to say so (#5502).
OWNER_LOAD_WAIT = 2.5
STILL_STARTING = "The TV or speaker is still starting this. Try again in a moment."


class HeadlessTransportMixin:
    """Receiver-owner transport commands."""

    def _after_portal_command(self) -> None:
        """Publish at once, then follow the receiver closely while it applies the command
        (#4000); with nothing playing, no extra receiver reads."""
        self._publish_portal_status()
        if self.owner.own_playback() or self.owner.external.active():
            self.external_watch.poke()

    def _set_captions(self, wanted: object) -> str:
        if not isinstance(wanted, bool):  # captions on the TV are unknown: never guess a toggle
            raise PortalRequestError(409, "Choose Captions on or Captions off.")
        reply = self.owner.handle("captions", {"on": wanted}, load_wait=OWNER_LOAD_WAIT)
        self._publish_portal_status()
        if not reply.get("accepted"):
            reason = reply.get("reason")
            raise PortalRequestError(
                409, STILL_STARTING if reason == "loading"
                else "The last captions request is still being sent. Try again in a moment."
                if reason == "captions_busy" else "The TV did not accept the captions request.")
        word = "on" if wanted else "off"
        if not reply.get("confirmed"):
            return (f"Captions {word} is not confirmed: the TV has not answered yet. "
                    "If nothing changes, try again in a moment.")
        return (f"Asked the TV to turn YouTube captions {word}."
                + (" If none appear, this video may have none." if wanted else ""))

    def _guest_level(self, value: int) -> int:
        current = None
        if value > volume_ceiling.GUEST_LIMIT:  # only lowering may pass: that needs a fresh read
            port = self.owner.bound_port()
            refresh = getattr(port, "refresh_audio", None)
            if port is None:
                current = (self.owner.external.snapshot() or {}).get("volume")
            elif refresh is not None and self.owner._load_idle.is_set():  # a read would wait for a LOAD
                current = refresh().get("volume")
        level = volume_ceiling.guest_percent(value, current)
        if level is None:
            raise PortalRequestError(409, GUEST_VOLUME_LIMITED)
        return level

    def _transport(self, operation: str, payload: dict) -> str:
        """play_pause, stop and seek through the receiver owner (portal and MPRIS share this)."""
        if operation == "subtitle_toggle":
            return (self._set_captions(payload.get("value")) if self.owner.youtube_captions() is not None
                    else self._subtitle_command(operation, payload))
        status = self.owner.room.snapshot()["playback"]["status"]
        args: dict = {}
        if operation == "play_pause":
            command = "pause" if status == "playing" else "resume"
            external = self._external_status(self.now_playing is not None)
            if external is not None:  # another app's media: toggle from what the receiver shows
                command = "resume" if external["paused"] else "pause"
        elif operation == "stop":
            command = "stop"
        elif operation == "volume":
            value = payload.get("value")
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
                raise PortalRequestError(400, "Volume must be from 0 to 100")
            if payload.get("guest"):  # set by the server from the session, never by the browser
                value = self._guest_level(value)
            command, args = "volume", {"level": value / 100}
        elif operation == "mute":
            muted = payload.get("value")  # absent: toggle from a fresh receiver read
            if muted is not None and not isinstance(muted, bool):
                raise PortalRequestError(400, "Mute must be on or off")
            command, args = "mute", {"muted": muted}
        else:
            value = payload.get("value")
            if isinstance(value, bool) or not isinstance(value, (int, float)) or abs(value) > 1e12:
                raise PortalRequestError(400, "Seek position must be a number")
            command, args = "seek", {"position": float(value)}
        reply = self.owner.handle(command, args, load_wait=OWNER_LOAD_WAIT)
        self._publish_portal_status()
        if not reply.get("accepted"):
            if reply.get("reason") == "loading":
                raise PortalRequestError(409, STILL_STARTING, code="cast.still_starting")
            if reply.get("reason") == "no_volume_control":
                raise PortalRequestError(409, f"Receiver {command} is unavailable")
            if reply.get("reason") == "not_seekable":
                raise PortalRequestError(409, "This stream cannot be moved from SmoothCast")
            if reply.get("reason") == "mute_state_unknown":
                raise PortalRequestError(409, "The receiver did not report its mute state")
            raise PortalRequestError(409, NO_RECEIVER_REASON if reply.get("reason") == "no_receiver_owner"
                                     else "There is nothing playing" if reply.get("reason") == "not_playing"
                                     else "The receiver did not accept that command.")
        return "Command received; checking receiver state."
