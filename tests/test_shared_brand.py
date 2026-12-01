"""The native and browser brand share one small, self-contained SVG."""
from xml.etree import ElementTree as ET

import pytest

import portal
import smoothcast_assets


def _strip_namespace(mark):
    """Local-name view of a parsed mark, whether or not it declares a namespace."""
    for element in mark.iter():
        if element.tag.startswith("{"):
            element.tag = element.tag.rsplit("}", 1)[-1]
    return mark


def test_brand_mark_is_shared_and_has_unique_gradient_ids():
    marks = [_strip_namespace(ET.fromstring(smoothcast_assets.brand_svg(name)))
             for name in ("scBrand", "scBoot", "scNative")]
    geometry = [[p.get("d") for p in mark.findall(".//path")] for mark in marks]
    assert len(geometry[0]) == 2
    assert geometry[0] == geometry[1] == geometry[2]
    for mark, name in zip(marks, ("scBrand", "scBoot", "scNative")):
        gradient = mark.find(".//linearGradient")
        assert gradient is not None
        assert gradient.get("id") == name + "Blue"
        assert mark.get("viewBox") == "0 0 120 120"
        assert mark.get("aria-hidden") == "true"


def test_browser_marks_carry_no_xml_namespace_but_native_does():
    """An inline HTML mark needs no SVG namespace; only the native decoder does.

    The served-page URL guard forbids a bare ``http://`` literal, so the browser
    marks must not declare the SVG XML namespace (an HTML ``<svg>`` is already in
    it). The native mark is parsed standalone and keeps the namespace.
    """
    for name in ("scBrand", "scBoot"):
        assert "http://" not in smoothcast_assets.brand_svg(name), name
    native = ET.fromstring(smoothcast_assets.brand_svg("scNative"))
    assert native.tag == "{http://www.w3.org/2000/svg}svg"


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
