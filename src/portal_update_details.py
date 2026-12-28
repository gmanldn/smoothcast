"""Plain-words update details for the web header control (#5487). GTK-free, no I/O.

The header button has room for two short lines. While an update waits (often for
a whole film) that hid which version is installed, which one is coming, why it
is waiting and what happens next. ``details`` turns one runner ``snapshot()``
into those four ordered rows, plus a one-line ``summary`` (the next step) for the
collapsed strip. Routine states (up to date, checking, off) return
``None``: there is nothing to explain, so the page shows nothing.

Every sentence here describes only what the snapshot already states. Nothing is
promised that the runner did not report.
"""
from __future__ import annotations

# States worth explaining. Everything else is routine and stays silent.
_SHOWN = ("available", "deferred", "waiting", "updating", "restarting", "failed", "blocked")
_TONE = {"available": "warn", "deferred": "warn", "waiting": "warn", "updating": "busy",
         "restarting": "busy", "failed": "bad", "blocked": "bad"}
_HEADLINE = {
    "available": "Update ready to install",
    "deferred": "Update ready, waiting to install",
    "waiting": "Update downloaded, being verified",
    "updating": "Installing the update",
    "restarting": "Restarting SmoothCast",
    "failed": "Update did not finish",
    "blocked": "Updates need attention",
}
# Restart refusals that need a person, not patience.
_NEEDS_ATTENTION = ("not_wired",)


def _clean(value: object, limit: int = 240) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _revision(value: object) -> str:
    text = _clean(value, 40).lower()
    return text[:7] if len(text) >= 7 and all(c in "0123456789abcdef" for c in text) else ""


def _installed(identity: object) -> str:
    data = identity if isinstance(identity, dict) else {}
    label = _clean(data.get("label"), 160)
    if label:
        return label
    version, revision = _clean(data.get("version"), 40), _revision(data.get("revision"))
    if version and revision:
        return f"{version} (build {revision})"
    return version or (f"build {revision}" if revision else "Not reported")


def _incoming(snap: dict) -> str:
    label = _clean(snap.get("candidate_label"), 160) or _clean(snap.get("target_version"), 80)
    revision = _revision(snap.get("latest_revision"))
    if not label:
        label = f"build {revision}" if revision else "Not reported yet"
    behind = snap.get("behind")
    # An installed copy only knows "newer", not how many changes (#5677).
    if (snap.get("behind_known") is not False
            and isinstance(behind, int) and not isinstance(behind, bool) and behind > 0):
        label += f" · {behind} change{'' if behind == 1 else 's'} newer"
    return label


def _next(state: str, snap: dict, *, can_start: bool) -> str:
    if state in ("available", "deferred"):
        if snap.get("rechecking") is True:
            return "Wait for the current check to finish before activation."
        if snap.get("discovery_failed") is True:
            return ("Check again to refresh the retained candidate before activation." if can_start else
                    "Wait for a successful check on the SmoothCast computer before activation.")
    if state == "deferred":
        if snap.get("needs_restart") is False:
            return "Applies in the background. Nothing restarts and playback continues."
        if snap.get("bounce_blocked") in _NEEDS_ATTENTION:
            return "Needs attention on the SmoothCast computer before it can install."
        if snap.get("casting") is True:
            return ("Installs and restarts by itself as soon as playback and transfers finish. "
                    "Nothing playing is interrupted.")
        return "Installs and restarts by itself when it is safe. This page reconnects afterwards."
    if state == "available":
        if snap.get("restart_scope") == "none":
            return "Applies by itself in the background. Nothing restarts."
        if not can_start:
            return "Open SmoothCast in the browser on its own computer to install it."
        return "Press Update to install now. SmoothCast restarts and this page reconnects by itself."
    if state == "waiting":
        return "Installs once the downloaded build passes verification. Nothing to do."
    if state == "updating":
        return "The verified build is being installed. This page updates by itself."
    if state == "restarting":
        return "This page reconnects by itself. Reload it if nothing changes after a minute."
    if state == "failed" and snap.get("failed_step") == "check":
        return "The installed version keeps running. SmoothCast checks again by itself."
    if state == "failed":
        return ("The installed version keeps running. Check again to retry." if can_start
                else "The installed version keeps running. Retry from the SmoothCast computer.")
    return "The installed version keeps running until this is resolved on the SmoothCast computer."


def details(snapshot: object, *, identity: object = None, can_start: bool = False) -> dict | None:
    """Rows for the update details panel, or ``None`` when the state is routine."""
    snap = snapshot if isinstance(snapshot, dict) else {}
    state = snap.get("state")
    if not isinstance(state, str) or state not in _SHOWN:
        return None
    incoming = _incoming(snap)
    status = _clean(snap.get("message")) or _HEADLINE[state]
    rechecking = state in ("available", "deferred") and snap.get("rechecking") is True
    retained = state in ("available", "deferred") and snap.get("discovery_failed") is True
    if rechecking:
        status = "Checking the retained candidate before activation."
    elif retained:
        status = "The latest update check did not finish; the downloaded build is kept."
    following = _next(state, snap, can_start=can_start)
    rows = [["Installed", _installed(identity)], ["New version", incoming],
            ["Status", status], ["Next", following]]
    checking = state == "failed" and snap.get("failed_step") == "check"
    if checking:
        rows.pop(1)  # no new version was found, so there is none to name
    reason = _clean(snap.get("failure_reason"), 120)
    if state == "failed" and reason:
        rows.append(["Technical detail", reason])
    # The page remembers a dismissal per key: a new candidate or state shows again.
    key = f"{state}|{incoming}"
    return {"key": key, "state": state, "tone": "busy" if rechecking else "warn" if checking or retained else _TONE[state],
            "headline": ("Checking retained update" if rechecking else
                         "Could not check for updates" if checking or retained else _HEADLINE[state]),
            "summary": following, "rows": rows}
