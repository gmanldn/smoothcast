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


def start_first_check(runner: object, snapshot: dict) -> bool:
    """Start one background check when nothing has checked yet (headless, or the desktop
    window is unmapped), so the home screen learns about updates. ``check()`` claims its
    state first, so concurrent polls cannot overlap fetches. Returns whether one started."""
    if snapshot.get("state") != "idle":
        return False
    import task_runtime
    rt = task_runtime.shared()
    return rt.submit("network", rt.scope(deadline=120.0), lambda _s: runner.check()) is not None


_INSTALL_TONES = {
    "ready": "info", "awaiting_idle": "info", "waiting_checks": "busy", "available": "info",
    "preparing": "busy", "confirming": "busy", "checking": "busy", "verifying": "busy",
    "fault": "warn", "untrusted": "warn", "rolled_back": "warn", "unconfirmed": "warn",
    "activation_mismatch": "warn", "off": "info",
}
_INSTALL_RESTART = frozenset({"ready", "awaiting_idle"})


def install_status(cfg: object, root: object, *, playing: bool = False) -> dict:
    """Offline staged/restart/rollback status plus the update settings, for the web (#2285, #138).

    Mirrors the Preferences row (``update_status.describe`` over ``update_facts``) with no GTK,
    network or writes. Any failure yields ``available: False`` rather than a guessed status.
    """
    cfg = cfg if isinstance(cfg, dict) else {}
    channel = cfg.get("update_channel")
    settings = {"channel": channel if channel in ("develop", "main") else "develop",
                "check_release_updates": cfg.get("check_release_updates") is True,
                "channels": ["develop", "main"]}
    try:
        import update_facts
        import update_status
        status = update_status.describe(update_facts.facts_for_preferences(
            cfg, root=root, playing=playing))
    except Exception:  # noqa: BLE001 - unreadable markers must not break the home status
        return {"available": False, "settings": settings}
    return {"available": True, "settings": settings, "state": status.state,
            "headline": _clean(status.headline), "detail": _clean(status.detail),
            "running_line": _clean(status.running_line), "channel_line": _clean(status.channel_line),
            "tone": _INSTALL_TONES.get(status.state, "ok"),
            "restart_needed": status.state in _INSTALL_RESTART}
