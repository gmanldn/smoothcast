"""Apply a web/room colour adjustment to the active local session (#635).

Extracted from ``cast_av`` so the AV controller stays within budget. GTK-free
logic against the window; the caller owns the GTK thread.
"""
from __future__ import annotations

import picture_adjustments
from config_persistence import save_config


def apply_picture_choice(w, key: str, value) -> bool:
    """Save one colour adjustment for the current film and re-encode at its position."""
    if (w._syncing or w.media is None or w.external or w.busy
            or key not in picture_adjustments.DEFAULTS):
        return False
    session = w.session
    state = getattr(session, "state", None)
    path = str(w.media.path)
    if (session is None or state is None or state.file != path
            or session.mode == "dlna"):
        return False
    number = picture_adjustments.validated(key, value)
    preset = picture_adjustments.for_path(w.cfg, path)
    if preset.get(key) == number:
        return True
    preset[key] = number
    presets = w.cfg.get(picture_adjustments.CONFIG_KEY)
    if not isinstance(presets, dict):
        presets = {}
    presets[path] = preset
    w.cfg[picture_adjustments.CONFIG_KEY] = presets
    save_config(w.cfg)
    position = w.tracker.value() or 0.0
    w.busy = True
    w._refresh_controls()
    w.tracker.device_update(position, w.media.duration)
    w._restart_at(session, position)
    w.toast("Applying picture settings at current film position…")
    return True


def reset_picture(w) -> bool:
    """Restore original colours for the current film (desktop "Reset picture") and re-encode."""
    if w._syncing or w.media is None or w.external or w.busy:
        return False
    session = w.session
    state = getattr(session, "state", None)
    path = str(w.media.path)
    if (session is None or state is None or state.file != path
            or session.mode == "dlna"):
        return False
    presets = w.cfg.get(picture_adjustments.CONFIG_KEY)
    if not isinstance(presets, dict) or path not in presets:
        return True  # already original
    presets.pop(path)
    w.cfg[picture_adjustments.CONFIG_KEY] = presets
    save_config(w.cfg)
    position = w.tracker.value() or 0.0
    w.busy = True
    w._refresh_controls()
    w.tracker.device_update(position, w.media.duration)
    w._restart_at(session, position)
    w.toast("Restoring original colours at current film position…")
    return True
