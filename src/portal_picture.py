"""Bounded colour-adjustment metadata for the portal state document (#635).

Extracted from ``cast_portal`` so its state builder stays within budget. Pure:
reads only config and the current media.
"""
from __future__ import annotations

import action_state
import picture_adjustments


def picture_state(w, media, media_matches: bool) -> tuple[dict, dict, bool]:
    """Effective colour settings for the current film, its bounds and capability."""
    path = getattr(media, "path", None) if media_matches else None
    picture = picture_adjustments.for_path(w.cfg, path)
    can_adjust = bool(media_matches and action_state.can_adjust_picture(
        w.session, w.external, w.busy, media))
    return picture, picture_adjustments.BOUNDS, can_adjust
