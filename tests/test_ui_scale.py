"""#9854 one enforced spacing, radius, type and weight scale for the browser room page."""
from __future__ import annotations

import re

import pytest

import portal
import portal_page_scale_css
import ui_scale
from ui_tokens import RADIUS, SPACING


def _styles(html: str) -> str:
    return "\n".join(re.findall(r"<style\b[^>]*>(.*?)</style>", html, flags=re.S))


@pytest.mark.parametrize("written, served", [
    ("padding:6px 10px 14px 18px", "padding:8px 8px 12px 16px"),
    ("margin:9px 0 7px", "margin:8px 0 8px"),
    ("gap:.35rem", "gap:.25rem"),
    ("row-gap:5px;column-gap:11px", "row-gap:4px;column-gap:12px"),
    ("padding:20px 24px 28px", "padding:22px 22px 32px"),
    ("border-radius:3px 18px", "border-radius:4px 14px"),
    ("border-top-left-radius:8px", "border-top-left-radius:10px"),
    ("font-size:.84rem", "font-size:.8125rem"),
    ("font-size:.62rem", "font-size:.6875rem"),
    ("font-size:15px", "font-size:14px"),
    ("font-weight:650", "font-weight:700"),
    ("font-weight:780", "font-weight:800"),
    ("font-weight:900", "font-weight:850"),
    ("font-weight:500", "font-weight:600"),
    ("font:650 .78rem/1.2 system-ui", "font:700 .75rem/1.2 system-ui"),
    ("font:0.84rem/1.45 ui-monospace,monospace", "font:0.8125rem/1.45 ui-monospace,monospace"),
])
def test_off_scale_literals_snap_to_the_nearest_step(written, served):
    assert ui_scale.snap_css(written) == served
    assert ui_scale.snap_css(served) == served


@pytest.mark.parametrize("kept", [
    "padding:var(--sc-space-md) 0",          # tokens
    "padding:calc(1px + 6px)",               # arithmetic
    "font-size:clamp(1rem,2vw,2rem)",        # fluid type
    "margin:-6px auto 0 2px",                # negative offsets and hairlines
    "margin:136px 0 44px",                   # structural offsets
    "border-radius:50%", "border-radius:999px", "border-radius:2px",
    "font-size:2.2rem", "font-size:1.0625rem",  # display sizes and the owner-set action size
    "font:16px system-ui,sans-serif", "font:inherit",
    "scroll-margin-top:10px", "--gap:6px",   # other properties
    "line-height:1.35", "width:650px", "z-index:650", "font-weight:800", "font-weight:850",
])
def test_tokens_functions_and_structural_values_are_left_as_written(kept):
    assert ui_scale.snap_css(kept) == kept


def test_scales_extend_the_shared_tokens():
    assert set(SPACING.values()) <= set(ui_scale.SPACE_STEPS)
    assert {v for k, v in RADIUS.items() if k != "pill"} <= set(ui_scale.RADIUS_STEPS)
    assert min(ui_scale.TYPE_STEPS) >= 11  # no text below 11px


def test_only_style_blocks_and_style_attributes_change():
    html = ('<p style="margin:9px 0">padding:9px</p><script>var s="padding:9px";</script>'
            "<style>p{padding:9px}</style>")
    assert ui_scale.snap_page(html) == (
        '<p style="margin:8px 0">padding:9px</p><script>var s="padding:9px";</script>'
        "<style>p{padding:8px}</style>")


def test_the_served_room_page_has_no_off_scale_spacing_radius_type_or_weight():
    page = portal._page(room_name="Room").decode("utf-8")
    assert ui_scale.off_scale(_styles(page)) == []
    inline = "\n".join(re.findall(r'\bstyle="([^"<>]*)"', page))
    assert ui_scale.off_scale(inline) == []


def test_snapping_the_served_page_again_changes_nothing():
    page = portal._page(room_name="Room").decode("utf-8")
    assert ui_scale.snap_page(page) == page


def test_the_role_contract_is_the_last_sheet_of_the_page_stylesheet():
    head = portal._page_template().split("</style>", 1)[0]
    assert head.rstrip().endswith(ui_scale.snap_css(portal_page_scale_css.CSS).rstrip())
    assert "--sc-card-pad:var(--sc-space-md)" in portal_page_scale_css.CSS


def test_now_playing_shares_the_pane_title_size_with_every_other_pane():
    import portal_pane_identity_css
    sized = [rule for rule in portal_pane_identity_css.CSS.split("}") if "font-size:clamp(1.15rem" in rule]
    assert len(sized) == 1 and "#playbackHeading" in sized[0] and "#queueHeading" in sized[0]
