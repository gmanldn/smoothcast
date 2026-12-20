"""Preview window of the web live pane (#635, #2076, #3254). GTK-free.

OWNER CONTRACT (docs/WEB_DESKTOP_PARITY.md, tests/test_live_pane_contract.py): the window
is NOT kept updated while playing. It changes only (1) when media loads: the host's
cover art (``/api/cover``) inside a visible SmoothCast frame, or a bordered placeholder
when there is none, and (2) when the user scrubs: a real still from the room's
scrub-frame cache (``/api/preview``, #2071), shown WITHOUT the frame. Scrubbing never
touches playback itself; the page's seek control does that. Stills stay until the next
scrub or the next media. One request in flight per kind, bounded retries, frames drawn
to canvases because the page CSP has no ``blob:``.
"""
from __future__ import annotations

import portal_brand_scene
import smoothcast_assets
from portal_live_poster_js import (
    COVER_MAX_TRIES as COVER_MAX_TRIES,
    MAX_TRIES as MAX_TRIES, RETRY_MS as RETRY_MS, SETTLE_MS as SETTLE_MS, SCRIPT as SCRIPT)
from portal_live_poster_style import CSS as CSS, FADE_MS as FADE_MS


def panel_html() -> str:
    """Style and script; the script moves its figure into the Now Playing card."""
    scene = portal_brand_scene.city_svg("idle")
    mark = smoothcast_assets.brand_svg("scIdle")
    live = portal_brand_scene.city_svg("live")
    emblem = smoothcast_assets.brand_svg("scLive")
    return (f'<template id="scIdleBrand">{scene}<div class="lp-brand-mark">{mark}</div></template>'
            f'<template id="scLiveBrand"><div class="np-brand" aria-hidden="true">{live}<div class="np-brand-mark">{emblem}</div></div></template>'
            f'<style>{CSS}</style><script type="text/javascript">{SCRIPT}</script>')
