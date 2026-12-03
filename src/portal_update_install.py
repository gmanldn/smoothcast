"""Offline staged/restart/rollback update status for the web home screen (#2285, #138).

GUI-free; split from ``portal_update_status`` to keep that module small.
"""
from __future__ import annotations

from portal_update_status import _clean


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
