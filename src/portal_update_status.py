"""Plain-words update status for the web home screen (#2285). GTK-free, no I/O.

One pure function maps what an update runner reports (``snapshot()``) to a headline,
detail, tone and at most one safe action. Downloading or staging is never described as
an update running, and a restart is only mentioned when the runner says one is needed.
"""
from __future__ import annotations

import threading
import time

_CHECK_LOCK = threading.Lock()
# Fast current-build discovery; keep ready candidates stable and retain retry backoff.
_CHECK_INTERVAL = {"idle": 60, "waiting": 60, "failed": 60, "current": 30, "available": 300, "paused": 60, "deferred": 120}

# state -> (headline, tone, action). Detail comes from the runner's own message.
_STATES = {
    "idle": ("Updates not checked yet", "info", "check"),
    "checking": ("Checking for updates…", "busy", None),
    "current": ("SmoothCast is up to date", "ok", "check"),
    "available": ("An update is ready", "info", "update"),
    "waiting": ("Update downloaded, awaiting release verification", "warn", "check"),
    "updating": ("Installing the update…", "busy", None),
    "restarting": ("Restarting. This page reconnects by itself.", "busy", None),
    "failed": ("Update did not finish", "warn", "check"),
    "blocked": ("Updates need attention", "warn", None),
    "paused": ("Automatic updates off", "info", None),
    "deferred": ("Update prepared", "info", "check"),
}
_ACTION_LABELS = {"check": "Check for updates"}
# No updater attached (the headless daemon, #3412): say so plainly, neutral tone, no action.
# Never "up to date": nothing was checked.
UNAVAILABLE = "Updating from this page isn't available yet in this version."


def unavailable_home() -> dict:
    """Home status block for an install whose page has no updater attached."""
    return {"state": "unavailable", "headline": UNAVAILABLE, "detail": "", "tone": "info",
            "action": None, "action_label": "", "restarts": False, "busy": False}


def _clean(value: object, limit: int = 240) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _same_words(a: str, b: str) -> bool:
    fold = lambda text: text.lower().rstrip(". …")  # noqa: E731 - tiny local normaliser
    return bool(a) and fold(a) == fold(b)


def home_status(snapshot: object, *, can_start: bool) -> dict:
    """Status block for ``snapshot``; ``can_start`` is whether this viewer may act."""
    snap = snapshot if isinstance(snapshot, dict) else {}
    raw = snap.get("state")
    state = raw if isinstance(raw, str) and raw in _STATES else "idle"
    headline, tone, action = _STATES[state]
    # ``restart_scope`` is advisory: only an explicit "none" promises no restart.
    restarts = snap.get("restart_scope") != "none"
    label = _clean(snap.get("candidate_label")) or _clean(snap.get("target_version"))
    if state == "deferred" and label:
        headline = f"Update {label} prepared"
    if state == "available" and label:
        headline = f"Update {label} is ready"
    if action == "update":
        action_label = "Install update and restart controls" if restarts else "Install update"
    else:
        action_label = _ACTION_LABELS.get(action or "", "")
    if not can_start:
        action, action_label = None, ""
    detail = _clean(snap.get("message"))
    if _same_words(detail, headline):
        detail = ""  # never say the same thing twice in one line
    return {"state": state, "headline": headline, "detail": detail,
            "tone": tone, "action": action, "action_label": action_label,
            "restarts": bool(restarts and state in ("available", "updating", "restarting")),
            "busy": tone == "busy"}


def reconcile_install_status(install: dict, snapshot: dict) -> dict:
    """The offline stage is evidence of a download, never authority to restart.

    Keep installation metadata for Settings, but replace any contradictory
    restart recommendation with the live runner's actual blocking reason.
    """
    state = snapshot.get("state")
    if not install.get("restart_needed") or state not in ("blocked", "failed", "unavailable", "waiting", "paused", "deferred"):
        return install
    if state in ("paused", "deferred"):
        return {**install, "state": "off" if state == "paused" else "awaiting_idle",
                "restart_needed": False, "tone": "info",
                "headline": _STATES[state][0], "detail": _clean(snapshot.get("message"))}
    return {**install, "state": "fault", "restart_needed": False, "tone": "warn",
            "headline": "Update staged, but activation is unavailable",
            "detail": _clean(snapshot.get("message")) or "Check for updates before restarting."}


def schedule_check(runner, snapshot: dict, *, manual: bool = False,
                   clock=time.monotonic, runtime=None) -> bool:
    """Coalesce HTTP polls and manual checks into one background request.

    A pending release verdict is not terminal. Recheck while a browser is
    open, even if the runner previously reported current or failed. The
    installed runner's transaction and activation fences remain authoritative.
    """
    import os
    if not manual and os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        return False
    state = snapshot.get("state")
    if state not in _CHECK_INTERVAL and not (manual and state == "blocked"):
        return False
    if runtime is None:
        import task_runtime
        runtime = task_runtime.shared()
    with _CHECK_LOCK:
        previous = getattr(runner, "_portal_check_request", None)
        now = clock()
        if previous is not None:
            started, future = previous
            if not future.done():
                return False
            # An idle verified candidate can advance at the service tick; do not
            # repeatedly stage while a cast/transfer is still holding the fence.
            interval = 10 if state == "deferred" and snapshot.get("casting") is False else _CHECK_INTERVAL.get(state, 60)
            if not manual and now - started < interval:
                return False
        future = runtime.submit("network", runtime.scope(deadline=120.0),
                                lambda _s: runner.check())
        if future is None:
            return False
        runner._portal_check_request = (now, future)
        return True


def start_first_check(runner: object, snapshot: dict) -> bool:
    """Start or periodically refresh a check on authenticated status polling."""
    return schedule_check(runner, snapshot)
