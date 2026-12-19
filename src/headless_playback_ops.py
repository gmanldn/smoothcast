"""GTK-free playback ops the web host controls call on the app owner (#3286, #2094).

``portal_host_playback.apply`` drives the owner through ``MainWindow`` methods.
``HeadlessPlaybackOps`` is a mixin giving the windowless ``HeadlessPortalHost``
the same names, built only on what the host already has (``cfg``, ``_save``,
``owner``, ``now_playing``, ``_cast_path``, ``_publish_portal_status``) and never
editing ``cast_session``. Speed is persisted for the next cast: the receiver port
has no live speed change yet (that needs a ``cast_session`` plan, see the issue).
"""
from __future__ import annotations

import pathlib
import time

import playback_state
import session_plan
import settings


class HeadlessPlaybackOps:
    speed_applies_live = False  # saved for the next cast; the web response says so

    def _sleep_timer(self, minutes: int) -> None:
        minutes = max(0, int(minutes))
        self.cfg["sleep_timer_minutes"] = minutes
        self.cfg["sleep_timer_deadline"] = playback_state.sleep_deadline(time.time(), minutes)
        self._save(self.cfg)

    def sleep_tick(self, now: float | None = None) -> bool:
        """Stop playback once the timer expires. Returns True when it fired (call about once a second)."""
        deadline = settings.PlaybackSettings.from_config(self.cfg).sleep_deadline
        if not playback_state.timer_expired(deadline, time.time() if now is None else now):
            return False
        self.cfg["sleep_timer_deadline"] = 0.0
        self.cfg["sleep_timer_minutes"] = 0
        self._save(self.cfg)
        if self.now_playing is not None:
            self.owner.handle("stop", {})
            self._publish_portal_status()
        return True

    def _bookmark_current(self) -> tuple[str | None, float | None]:
        state = self.owner.room.snapshot()["playback"]
        item = self.now_playing
        if item is None:
            return None, None
        return item, float(state["position"] or 0.0)

    def open_recent(self, index: int) -> None:
        recents = settings.HistorySettings.from_config(self.cfg).recents
        if type(index) is int and 0 <= index < len(recents):
            path = pathlib.Path(recents[index])
            if path.is_file():
                self._cast_path(path, 0.0)

    def _set_speed(self, speed: float) -> None:
        self.cfg["playback_speed"] = session_plan.clamp_speed(speed)
        self._save(self.cfg)

    def seek_to(self, target: float, *, feedback_label: str | None = None, **_ignored) -> bool:
        reply = self.owner.handle("seek", {"position": max(0.0, float(target))})
        self._publish_portal_status()
        return bool(reply.get("accepted"))
