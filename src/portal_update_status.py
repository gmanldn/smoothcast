"""Plain-words update status for the web home screen (#2285). GTK-free, no I/O.

One pure function maps what an update runner reports (``snapshot()``) to a headline,
detail, tone and at most one safe action. Downloading or staging is never described as
an update running, and a restart is only mentioned when the runner says one is needed.
"""
from __future__ import annotations

# state -> (headline, tone, action). Detail comes from the runner's own message.
_STATES = {
    "idle": ("Updates not checked yet", "info", "check"),
    "checking": ("Checking for updates…", "busy", None),
    "current": ("SmoothCast is up to date", "ok", "check"),
    "available": ("An update is ready", "info", "update"),
    "waiting": ("Update downloaded, checking it is safe", "busy", None),
    "updating": ("Installing the update…", "busy", None),
    "restarting": ("Restarting. This page reconnects by itself.", "busy", None),
    "failed": ("Update did not finish", "warn", "check"),
    "blocked": ("Updates need attention", "warn", None),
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
    if not install.get("restart_needed") or state not in ("blocked", "failed", "unavailable"):
        return install
    return {**install, "state": "fault", "restart_needed": False, "tone": "warn",
            "headline": "Update staged, but activation is unavailable",
            "detail": _clean(snapshot.get("message")) or "Check for updates before restarting."}


def start_first_check(runner: object, snapshot: dict) -> bool:
    """Start one background check when nothing has checked yet (headless, or the desktop
    window is unmapped), so the home screen learns about updates. ``check()`` claims its
    state first, so concurrent polls cannot overlap fetches. Returns whether one started."""
    import os
    if os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1" or snapshot.get("state") != "idle":
        return False
    import task_runtime
    rt = task_runtime.shared()
    return rt.submit("network", rt.scope(deadline=120.0), lambda _s: runner.check()) is not None

