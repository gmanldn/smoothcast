"""The native and browser brand share one small, self-contained SVG."""
from xml.etree import ElementTree as ET

import pytest

import portal
import smoothcast_assets


def test_brand_mark_is_shared_and_has_unique_gradient_ids():
    namespace = {"s": "http://www.w3.org/2000/svg"}
    marks = [ET.fromstring(smoothcast_assets.brand_svg(name))
             for name in ("scBrand", "scBoot", "scNative")]
    geometry = [[p.get("d") for p in mark.findall(".//s:path", namespace)]
                for mark in marks]
    assert len(geometry[0]) == 2
    assert geometry[0] == geometry[1] == geometry[2]
    for mark, name in zip(marks, ("scBrand", "scBoot", "scNative")):
        gradient = mark.find(".//s:linearGradient", namespace)
        assert gradient is not None
        assert gradient.get("id") == name + "Blue"
        assert mark.get("viewBox") == "0 0 120 120"
        assert mark.get("aria-hidden") == "true"


def test_brand_rejects_unknown_instance():
    with pytest.raises(ValueError):
        smoothcast_assets.brand_svg("untrusted")


def test_browser_embeds_both_marks_without_external_asset():
    page = portal._page().decode("utf-8")
    for name in ("scBrand", "scBoot"):
        assert page.count(smoothcast_assets.brand_svg(name)) == 1
    assert "__SC_BOOT_BRAND__" not in page
    assert "__SC_HEADER_BRAND__" not in page
    assert 'aria-label="SmoothCast home"' in page
