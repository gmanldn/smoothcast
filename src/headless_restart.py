"""The daemon's answer to an update's restart request (#3393, #2007). GTK-free.

The updater classifies a staged build with ``setup/restart_scope`` and asks the running
core to restart for that verdict. ``none`` means nothing the running process loaded has
changed, so nothing restarts and live playback is untouched. ``core`` is refused while
a cast is live (owner ruling: an update never stops playback without consent) and, when
idle, refused honestly too: the daemon cannot yet relaunch itself, so exiting would
leave no core running.
"""
from __future__ import annotations

from headless_owner import OWNER_ID

SCOPE_NONE = "none"  # setup/restart_scope.SCOPE_NONE (setup/ is not on the daemon's path)
SCOPE_CORE = "core"  # setup/restart_scope.SCOPE_CORE


def _refuse(reason: str) -> dict:
    return {"accepted": False, "reason": reason, "command": "restart"}


def restart(owner, scope: str) -> dict:
    if scope == SCOPE_NONE:
        return {"accepted": True, "command": "restart", "scope": SCOPE_NONE, "restarting": False}
    if scope != SCOPE_CORE:
        return _refuse("bad_arguments")
    playback = owner.room.snapshot()["playback"]
    live = playback["owner"] == OWNER_ID and playback["status"] != "idle"
    return _refuse("live_cast" if live else "core_restart_unavailable")
