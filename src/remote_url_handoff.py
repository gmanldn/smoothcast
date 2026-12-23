"""Casting a remote URL straight to the receiver: the window-state handoff (GTK-free).

Moved verbatim out of ``cast_remote_url`` (docs/GTK_DELETION_MANIFEST.md, PR 2) so the session engine
(``cast_session``) no longer imports a module that is deleted with the desktop window. Validation and the
Cast send live in ``url_control``; this mixin is the host-state handoff (release the old session and local
audio, mark the stream external) and reads only host attributes pinned by ``tests/test_host_contract.py``.
"""
from __future__ import annotations

import url_control
from ui_async import Async


class RemoteUrlHandoffMixin:
    def _cast_remote_url(self, value: str) -> None:
        # External URLs use Cast, not DLNA.
        if self._dlna_renderer() is not None:
            self.toast("Open URL currently requires a Google Cast target; choose Cast or open a local film", error=True)
            return
        url, problem = url_control.checked_media_url(value)
        if problem:
            self.toast(problem, error=True)
            return
        if self.busy:
            self.toast("Hold on — finishing the last command")
            return
        device = self._device()
        generation = getattr(self, "_remote_url_cast_generation", 0) + 1
        self._remote_url_cast_generation = generation

        def current() -> bool:
            return (not getattr(self, "_closing", False)
                    and getattr(self, "_remote_url_cast_generation", None) == generation
                    and self._device() == device)

        # The old session keeps serving the receiver until the replacement is
        # confirmed: a rejected or unconfirmed LOAD must not strand the TV.
        previous = self.session
        self.busy = True
        self._refresh_controls()
        self.toast(f"Opening remote stream on {device}…")

        def work():
            ok, message = url_control.send_remote_url(device, url)
            if ok and previous is not None and current():
                previous.stop(device, send_stop=False)  # never a speculative remote Stop
            return ok, message

        def done(result):
            if not current():
                return
            ok, message = result
            self.busy = False
            if not ok:
                self._cast_failed(message or "Remote cast failed")
                return
            if self.session is previous:
                self.session = None
            self._stop_monitor()
            # Release local playback after handoff to prevent overlapping audio.
            self._unload_local_video()
            self.local_playback.stop()
            self.media = None
            self.now_playing = None
            self.external = True
            self._url_cast_url = url
            self._url_cast_seen = False
            self.tracker.clear()
            self._external_display_clock = None
            self._external_runtime = None
            self.np_title.set_text("Remote stream")
            self.toast(f"Remote stream sent to {device}")
            self._console(f"Remote stream sent to {device}")
            self._refresh_controls()
            self._poll_device()

        def failed(message):
            if current():
                self._cast_failed(message)

        Async.run(work, done=done, failed=failed, domain="transport")
