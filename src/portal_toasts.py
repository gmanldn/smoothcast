"""Bounded, dismissible in-page playback notifications (#3360, #2007).

Observe the existing state text; no polling, OS notifications or permission requests.
Static CSS and script live in ``portal_toast_assets`` (#5394).
"""
from __future__ import annotations

import notifications
import portal_toast_assets
import state_labels

MAX_TOASTS = 3
HIDE_MS = 7000


def _labels() -> dict[str, str]:
    return {key: state_labels.present(key.upper()).label for key in ("playing", "idle", "error", "offline")}


def transition(prev: str, cur: str) -> tuple[str, str] | None:
    """(kind, message) for a state-text change worth a toast, else None. Mirrors the page script."""
    if prev == cur:
        return None
    lab = _labels()
    if cur == lab["error"]:
        return "error", notifications.event_title(notifications.ERROR)
    if cur == lab["offline"]:
        return "warn", notifications.event_title(notifications.DEVICE_LOST)
    if cur == lab["idle"] and prev == lab["playing"]:
        return "info", notifications.event_title(notifications.FINISHED)
    return None


def panel_html() -> str:
    import portal_karaoke_queue_js  # with the page, not at daemon import (import budget)
    return portal_karaoke_queue_js.HTML + portal_toast_assets.style_and_script(labels=_labels(), max_toasts=MAX_TOASTS,
                                               hide_ms=HIDE_MS,
                                               titles=portal_toast_assets.messages())
