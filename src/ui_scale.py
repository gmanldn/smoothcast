"""One enforced geometry and type scale for the browser room page.

The room stylesheet is assembled from many modules written over time, so the
same intent arrived as 6, 7, 9 and 10 pixel gaps, sixty font sizes and a dozen
font weights. ``snap_page`` rewrites every literal spacing, radius, font-size
and font-weight in the assembled page's ``<style>`` blocks onto the scales
below, exactly as ``ui_tokens.snap_gtk_spacing`` already does for GTK. Because
it runs at assembly, CSS added later cannot drift off the scale.

Only literal lengths are touched. ``var()``, ``calc()``, ``clamp()``,
percentages, viewport units, negative offsets, hairlines of 2px or less and
structural offsets above the top step are left exactly as written.
"""
from __future__ import annotations

import re
from functools import lru_cache

from ui_tokens import RADIUS, SPACING

BASE_PX = 16
# Spacing: the shared tokens plus one web-only outer step for page gutters.
SPACE_STEPS = (*sorted(SPACING.values()), 32)
SPACE_CEILING = 32  # larger literals are structural offsets, not rhythm
# Radius: 4px for small marks (checkboxes, meters, keys), then the shared tokens.
RADIUS_STEPS = (4, *sorted(v for k, v in RADIUS.items() if k != "pill"))
# Type, in pixels at the 16px root: micro, caption, small, compact, body, then headings.
TYPE_STEPS = (11, 12, 13, 14, 16, 18, 20, 24, 28)
TYPE_CEILING = 28  # display sizes (wordmark, splash) stay as designed
ACTION_TYPE_PX = 17  # owner-set size of the shared blue action buttons: kept exactly
# Weight: regular, medium, strong, then the two pinned display weights: 800 for the
# hero shared with GTK and 850 for the owner-set brand titles.
WEIGHT_STEPS = (400, 600, 700, 800, 850)

_SPACE_PROP = re.compile(
    r"(?<![-\w])((?:padding|margin)(?:-(?:top|right|bottom|left|inline|block)(?:-(?:start|end))?)?"
    r"|(?:row-|column-)?gap)(\s*:\s*)([^;{}]+)")
_RADIUS_PROP = re.compile(r"(?<![-\w])(border(?:-[a-z]+){0,2}-radius)(\s*:\s*)([^;{}]+)")
_SIZE_PROP = re.compile(r"(?<![-\w])(font-size)(\s*:\s*)([^;{}]+)")
_WEIGHT_PROP = re.compile(r"(?<![-\w])(font-weight)(\s*:\s*)([^;{}]+)")
_FONT_PROP = re.compile(r"(?<![-\w])(font)(\s*:\s*)([^;{}]+)")
_LENGTH = re.compile(r"(?<![-\w.#(])(\d*\.?\d+)(px|rem|em)\b")
_WEIGHT = re.compile(r"(?<![-\w.#(/])([1-9]\d\d)(?![\w.%/])")
_STYLE = re.compile(r"(<style\b[^>]*>)(.*?)(</style>)", re.S)
_INLINE = re.compile(r'(\bstyle=")([^"<>]*)(")')


def _nearest(value: float, steps: tuple[int, ...]) -> int:
    """Nearest step; an exact tie goes to the smaller one (the compact choice)."""
    return min(steps, key=lambda step: (abs(step - value), step))


def space_px(px: float) -> float:
    """Spacing in pixels on the scale. Hairlines and structural offsets are kept."""
    if px <= 2 or px > SPACE_CEILING:
        return px
    if px == 6:
        return 8  # 6px was the commonest control gap: 8 keeps targets apart
    return _nearest(px, SPACE_STEPS)


def radius_px(px: float) -> float:
    if px <= 2:
        return px
    if px >= 99:
        return RADIUS["pill"]
    return _nearest(px, RADIUS_STEPS)


def type_px(px: float) -> float:
    if px > TYPE_CEILING + 1 or px == ACTION_TYPE_PX:
        return px
    return _nearest(px, TYPE_STEPS)


def weight(value: int) -> int:
    if value < 500:
        return 400
    if value < 650:
        return 600
    if value < 780:
        return 700
    return 800 if value < 825 else 850


def _number(value: float) -> str:
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return text[1:] if text.startswith("0.") else text


def _plain(value: str) -> bool:
    """True when the value has no function other than var(): safe to rewrite."""
    return "(" not in re.sub(r"var\([^()]*\)", "", value)


def _lengths(value: str, snap) -> str:
    def one(match: re.Match[str]) -> str:
        amount, unit = float(match.group(1)), match.group(2)
        px = amount if unit == "px" else amount * BASE_PX
        snapped = snap(px)
        if snapped == px:
            return match.group(0)
        text = _number(snapped if unit == "px" else snapped / BASE_PX)
        if match.group(1).startswith("0.") and text.startswith("."):
            text = "0" + text  # keep the author's leading zero: shorthand parsers key on it
        return text + unit
    return _LENGTH.sub(one, value)


def _declaration(snap):
    def rewrite(match: re.Match[str]) -> str:
        value = match.group(3)
        if not _plain(value):
            return match.group(0)
        return match.group(1) + match.group(2) + _lengths(value, snap)
    return rewrite


def _weights(value: str) -> str:
    return _WEIGHT.sub(lambda m: str(weight(int(m.group(1)))), value)


def _font_shorthand(match: re.Match[str]) -> str:
    value = match.group(3)
    if not _plain(value):
        return match.group(0)
    size_and_rest = value.split("/", 1)
    head = _lengths(_weights(size_and_rest[0]), type_px)
    return match.group(1) + match.group(2) + "/".join([head, *size_and_rest[1:]])


def snap_css(css: str) -> str:
    """*css* with spacing, radius, font-size and font-weight literals on the scale."""
    css = _SPACE_PROP.sub(_declaration(space_px), css)
    css = _RADIUS_PROP.sub(_declaration(radius_px), css)
    css = _SIZE_PROP.sub(_declaration(type_px), css)
    css = _WEIGHT_PROP.sub(lambda m: m.group(1) + m.group(2) + _weights(m.group(3)), css)
    return _FONT_PROP.sub(_font_shorthand, css)


def snap_page(html: str) -> str:
    """*html* with every ``<style>`` block and inline ``style`` attribute snapped."""
    def block(match: re.Match[str]) -> str:
        return match.group(1) + snap_css(match.group(2)) + match.group(3)
    return _INLINE.sub(block, _STYLE.sub(block, html))


@lru_cache(maxsize=16)
def snapped(html: str) -> str:
    """``snap_page`` for markup that is the same on every request (pane bundles)."""
    return snap_page(html)


def off_scale(css: str) -> list[str]:
    """Declarations in *css* that ``snap_css`` would still change (empty when clean)."""
    found = []
    for pattern in (_SPACE_PROP, _RADIUS_PROP, _SIZE_PROP, _WEIGHT_PROP, _FONT_PROP):
        for match in pattern.finditer(css):
            if snap_css(match.group(0)) != match.group(0):
                found.append(match.group(0))
    return found
