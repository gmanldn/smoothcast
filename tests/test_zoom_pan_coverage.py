"""Clamping, stepping and manual-crop validation of zoom_pan (#3116)."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import zoom_pan as zp
from zoom_pan import View


@pytest.mark.parametrize("zoom,size", [(1, 1.0), (2, 0.5), (4, 0.25)])
def test_view_size(zoom, size):
    assert View(zoom).size() == size


@pytest.mark.parametrize("zoom", [0, 3, 8, -2, 1.5, "2", None])
def test_set_zoom_rejects_unsupported_levels(zoom):
    assert zp.set_zoom(View(2, 0.9, 0.1), zoom).zoom == 1


def test_set_zoom_reclamps_centre_into_new_window():
    v = zp.set_zoom(View(1, 0.0, 1.0), 4)
    assert (v.zoom, v.cx, v.cy) == (4, 0.125, 0.875)
    assert zp.set_zoom(View(4, 0.125, 0.875), 1) == View(1, 0.5, 0.5)       # 1x window covers the frame


@pytest.mark.parametrize("cx", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_centre_falls_back_to_middle(cx):
    v = zp._clamp_view(2, cx, cx)
    assert (v.cx, v.cy) == (0.5, 0.5)


def test_step_zoom_walks_and_saturates():
    v = View()
    seen = []
    for d in (1, 1, 1, 5):
        v = zp.step_zoom(v, d)
        seen.append(v.zoom)
    assert seen == [2, 4, 4, 4]
    for d in (-1, -1, -1, 0):
        v = zp.step_zoom(v, d)
        seen.append(v.zoom)
    assert seen[4:] == [2, 1, 1, 1]       # direction 0 is treated as zoom-out


def test_step_zoom_unknown_current_zoom_raises():
    with pytest.raises(ValueError):
        zp.step_zoom(View(zoom=3), 1)


def test_pan_moves_by_fraction_of_window_and_stays_inside():
    v = View(2, 0.5, 0.5)
    moved = zp.pan(v, 1, -1)
    assert moved.cx == pytest.approx(0.55) and moved.cy == pytest.approx(0.45)
    edge = View(2)
    for _ in range(50):
        edge = zp.pan(edge, 1, 1)
    assert (edge.cx, edge.cy) == (0.75, 0.75)
    for _ in range(100):
        edge = zp.pan(edge, -1, -1)
    assert (edge.cx, edge.cy) == (0.25, 0.25)
    assert zp.pan(View(1), 5, 5) == View(1, 0.5, 0.5)          # 1x cannot move


@pytest.mark.parametrize("w,h,view,rect", [
    (1920, 1080, View(2), (960, 540, 480, 270)),
    (1920, 1080, View(4, 0.125, 0.125), (480, 270, 0, 0)),
    (1920, 1080, View(4, 0.875, 0.875), (480, 270, 1440, 810)),
    (1921, 1081, View(1), (1920, 1080, 0, 0)),                   # odd frame: even crop, in bounds
    (3, 3, View(4), (2, 2, 0, 0)),                              # tiny frame: min 2x2
    (1, 1, View(1), (2, 2, 0, 0))])
def test_crop_rect(w, h, view, rect):
    assert zp.crop_rect(w, h, view) == rect


def test_crop_rect_always_even_and_in_bounds_for_odd_geometry():
    for width, height in ((1001, 777), (641, 481), (7, 5)):
        for zoom in zp.ZOOMS:
            for cx in (0.0, 0.33, 1.0):
                cw, ch, x, y = zp.crop_rect(width, height, zp._clamp_view(zoom, cx, 1 - cx))
                assert cw % 2 == ch % 2 == x % 2 == y % 2 == 0
                assert x >= 0 and y >= 0 and (x + cw <= width or width < 2) and (y + ch <= height or height < 2)


@pytest.mark.parametrize("args,expected", [
    ((100, 100, 0, 0, 100, 100), (100, 100, 0, 0)), ((100, 100, "11", "21", "31", "41"), (30, 40, 10, 20)),
    ((100, 100, "11", "21", "31.9", "41"), None),
    ((100, 100, 11, 21, 31, 41), (30, 40, 10, 20)), ((100, 100, 1.9, 2.9, 10.5, 10.5), (10, 10, 0, 2)),
    ((100, 100, -1, 0, 10, 10), None), ((100, 100, 0, -1, 10, 10), None), ((100, 100, 0, 0, 1, 10), None),
    ((100, 100, 0, 0, 10, 1), None), ((100, 100, 95, 0, 10, 10), None), ((100, 100, 0, 95, 10, 10), None),
    ((1, 100, 0, 0, 2, 2), None), ((100, 1, 0, 0, 2, 2), None),
    ((100, 100, None, 0, 10, 10), None), ((100, 100, "a", 0, 10, 10), None),
    ((100, 100, float("nan"), 0, 10, 10), None), ((100, 100, float("inf"), 0, 10, 10), None),
    ((100, 100, [1], 0, 10, 10), None)])
def test_validate_manual(args, expected):
    assert zp.validate_manual(*args) == expected


def test_crop_filter_variants():
    assert zp.crop_filter(1920, 1080) == [] and zp.crop_filter(1920, 1080, View(1)) == []
    assert zp.crop_filter(1920, 1080, View(2)) == ["crop=960:540:480:270"]
    assert zp.crop_filter(1920, 1080, manual=(10, 20, 640, 360)) == ["crop=640:360:10:20"]
    assert zp.crop_filter(1920, 1080, manual=(10, 20, 5000, 360)) == []          # invalid manual: no crop
    # manual wins over view, even when invalid
    assert zp.crop_filter(1920, 1080, View(4), manual=(-1, 0, 10, 10)) == []


def test_validate_manual_overflow_is_rejected_not_raised():
    assert zp.validate_manual(100, 100, 10**400, 0, 10, 10) is None
