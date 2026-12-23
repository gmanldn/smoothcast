"""Another sender's playback: passive status sample and raw control for ``CastReceiverPort``.

Split from ``cast_receiver_port`` as a mixin; same methods, same ``self`` contract.
"""
from __future__ import annotations

import time

import castctl


class CastReceiverExternalMixin:
    """Another sender's playback: passive status sample and raw control."""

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
        return info

    def _own_backend(self, name: str):
        """This receiver's own backend call (several receivers may be observed at once);
        the process-wide ``castctl`` route only when the backend lacks it."""
        method = getattr(self._backend, name, None)
        return method if callable(method) else getattr(castctl, name)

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
