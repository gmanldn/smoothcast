"""Another sender's playback: passive status sample and raw control for ``CastReceiverPort``.

Split from ``cast_receiver_port`` as a mixin; same methods, same ``self`` contract.
"""
from __future__ import annotations

import time

import castctl
import native_youtube
import playback_state


EXTERNAL_ASK = 10.0  # seconds between checks that another app's media is still there


class CastReceiverExternalMixin:
    """Another sender's playback: passive status sample and raw control."""

    _external_asked = float("-inf")

    # -- another sender's playback (#3920) ----------------------------------------
    def external_info(self, *, now: float | None = None) -> dict | None:
        """One status sample for external-cast observation, or None when unreachable.

        Attaches passively (never launches an app); a failed attach backs off
        ``ATTACH_RETRY`` seconds so an unreachable TV is not dialled every tick. With
        the pychromecast backend the read is its pushed cache, not receiver I/O."""
        now = time.monotonic() if now is None else now
        if not self._device:
            if now < self._attach_retry_at:
                return None
            try:
                self._attach()
            except Exception:  # noqa: BLE001 - observation is best effort, never a daemon crash
                self._attach_retry_at = now + self._attach_retry()
                return None
        try:
            info = self._own_backend("info")(self._device, timeout=2)
        except Exception:  # noqa: BLE001 - a status probe must not raise into the portal
            return None
        if info:
            self._note_audio(info)
            self._check_external(info, now)
        return info

    def _check_external(self, info: dict, now: float) -> None:
        """The cached report says another app is playing: ask now and then whether it
        still is, in case its last message was lost (#10658). The answer is pushed."""
        ours = self._session is not None or self._youtube_item is not None
        if (ours or castctl.player_state(info) not in playback_state.PLAYING_STATES
                or now - self._external_asked < EXTERNAL_ASK):
            return
        ask = getattr(self._backend, "request_media_status", None)
        if not callable(ask):
            return  # a backend without push reads the TV itself each time
        self._external_asked = now
        try:
            ask(self._device)
        except Exception:  # noqa: BLE001 - one unsent question; the connection reports its own loss
            return

    def _own_backend(self, name: str):
        """This receiver's own backend call (several receivers may be observed at once);
        the process-wide ``castctl`` route only when the backend lacks it."""
        method = getattr(self._backend, name, None)
        return method if callable(method) else getattr(castctl, name)

    def still_ours(self) -> bool:
        """A fresh read says the receiver's current media is the one we loaded (#9611).
        An unreadable or unidentified receiver is not."""
        if not self._loaded.is_set() or not self._device:
            return False
        try:
            info = self._own_backend("info")(self._device, timeout=2) or {}
        except Exception:  # noqa: BLE001 - unknown never authorises an automatic command
            return False
        if self._youtube_session is not None:
            return native_youtube.session(info) == self._youtube_session
        state = getattr(self._session, "state", None)
        if state is None:
            return False
        if state.mode == "direct":
            return playback_state.direct_owned_matches(info, state.title, state.direct_content_id)
        return bool(state.stream_url) and info.get("content_id") == state.stream_url

    def control_external(self, command: str, value: object = None) -> bool:
        """pause / resume / stop / seek / volume (0..1) / mute the receiver's current media,
        which another app started: raw receiver values, no local stream, clock or session."""
        if not self._device:
            return False
        if command in ("seek", "volume"):
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not 0 <= value < 1e12):
                return False
            args = (("seek", str(float(value))) if command == "seek"
                    else ("volume", str(max(0, min(100, round(value * 100))))))
        elif command == "mute":
            if not isinstance(value, bool):
                return False
            args = ("volumemute", "true" if value else "false")
        else:
            action = {"pause": "pause", "resume": "play", "stop": "stop"}.get(command)
            if action is None:
                return False
            args = (action,)
        if not self._loaded.wait(self._settle_timeout()):
            return False
        try:
            ok = bool(self._own_backend("command")(self._device, *args, timeout=self._transport_timeout())[0])
        except Exception:  # noqa: BLE001 - a refused command, never a daemon crash
            return False
        if ok and command == "volume":
            self._audio = {**self._audio, "volume": int(args[1])}
        elif ok and command == "mute":
            self._audio = {**self._audio, "muted": value}
        return ok
