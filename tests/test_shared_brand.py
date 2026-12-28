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
             for name in ("scBrand", "scBoot", "scIdle", "scNative")]
    geometry = [[p.get("d") for p in mark.findall(".//path")] for mark in marks]
    assert len(geometry[0]) == 2
    assert all(paths == geometry[0] for paths in geometry)
    for mark, name in zip(marks, ("scBrand", "scBoot", "scIdle", "scNative")):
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
    for name in ("scBrand", "scBoot", "scIdle"):
        assert "http://" not in smoothcast_assets.brand_svg(name), name
    native = ET.fromstring(smoothcast_assets.brand_svg("scNative"))
    assert native.tag == "{http://www.w3.org/2000/svg}svg"


def test_brand_rejects_unknown_instance():
    with pytest.raises(ValueError):
        smoothcast_assets.brand_svg("untrusted")


def test_browser_embeds_all_marks_without_external_asset():
    page = portal._page().decode("utf-8")
    for name in ("scBrand", "scBoot", "scIdle"):
        assert page.count(smoothcast_assets.brand_svg(name)) == 1
    assert "__SC_BOOT_BRAND__" not in page
    assert "__SC_HEADER_BRAND__" not in page
    assert 'aria-label="SmoothCast home"' in page


def test_inline_cityscapes_use_unique_ids_without_external_urls():
    from portal_brand_scene import city_svg

    for scope in ("boot", "idle", "header"):
        scene = city_svg(scope)
        assert "http://" not in scene and "https://" not in scene
        mark = ET.fromstring(scene)
        ids = {element.get("id") for element in mark.iter() if element.get("id")}
        assert ids and all(name.startswith("sc-city-" + scope + "-") for name in ids)
        assert scene in portal._page().decode("utf-8")


def test_standalone_pages_use_canonical_marks():
    import portal_screen_page

    screen = portal_screen_page.screen_page().decode()
    for scope in ("scScreenJoin", "scScreenStart"):
        assert screen.count(smoothcast_assets.brand_svg(scope)) == 1
    assert "__SC_SCREEN_" not in screen


def test_live_brand_instance_has_independent_svg_ids():
    import portal_live_poster

    assert "scLiveBlue" in smoothcast_assets.brand_svg("scLive")
    assert 'id="scLiveBrand"' in portal_live_poster.panel_html()
    assert 'data-sc-scene="live"' in portal_live_poster.panel_html()


def test_live_art_is_distinct_from_preview_and_keeps_shared_brand():
    from portal_brand_scene import city_svg
    from portal_live_poster import panel_html

    idle, live = (city_svg(scope) for scope in ("idle", "live"))
    preview, detail = (ET.fromstring(scene) for scene in (idle, live))
    for scope, mark, scene in (("idle", preview, idle), ("live", detail, live)):
        assert mark.get("viewBox") == "0 0 960 540"
        assert mark.get("aria-hidden") == "true"
        assert mark.get("focusable") == "false"
        assert mark.get("class") == "sc-cityscape"
        ids = [element.get("id") for element in mark.iter() if element.get("id")]
        assert ids and len(ids) == len(set(ids))
        assert all(name.startswith("sc-city-" + scope + "-") for name in ids)
        assert "http://" not in scene and "https://" not in scene
        assert city_svg(scope) == scene

    # Compare actual geometry, not just scope-specific gradient identifiers.
    preview_paths = {path.get("d") for path in preview.findall(".//path")}
    detail_paths = {path.get("d") for path in detail.findall(".//path")}
    assert preview_paths and detail_paths and preview_paths != detail_paths
    assert len(detail_paths - preview_paths) >= 5
    html = panel_html()
    assert html.count(idle) == html.count(live) == 1
    assert html.count(smoothcast_assets.brand_svg("scLive")) == 1
    assert idle in html.split('<template id="scLiveBrand">')[0]
    assert live in html.split('<template id="scLiveBrand">')[1].split("</template>")[0]

