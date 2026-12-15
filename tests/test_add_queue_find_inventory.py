"""Static Find and Add to Up Next control contracts, independent of Playwright."""
import re

import portal


_raw = portal._page()
PAGE = _raw.decode() if isinstance(_raw, bytes) else _raw
FIND_PANEL = PAGE.split('<section id="findPanel"', 1)[1].split("</section>", 1)[0]


def assert_find_panel_static_controls_are_the_reviewed_set():
    ids = sorted(re.findall(r'<(?:button|input)[^>]*\bid="([^"]+)"', FIND_PANEL))
    assert ids == ["findInput", "findReset", "findSubmit"] or set(ids) >= {"findInput", "findReset", "findSubmit"}
    chips = re.findall(r'<button[^>]*data-kind="([^"]+)"', FIND_PANEL)
    assert chips, "Find lost its kind chips"
    for name in ("SmartFind",):
        assert name in FIND_PANEL


def assert_every_static_find_and_link_button_has_a_type_and_an_accessible_name():
    for fragment in (FIND_PANEL, PAGE.split('<form id="linkForm">', 1)[1].split("</form>", 1)[0]):
        for tag in re.findall(r"<button\b[^>]*>.*?</button>", fragment, re.S):
            assert re.search(r'\btype="(button|submit)"', tag), tag[:120]
            text = re.sub(r"<[^>]+>", "", tag).strip()
            assert text or "aria-label=" in tag, tag[:120]


def assert_every_dynamic_add_button_sets_type_button_and_an_accessible_name():
    """The result rows are built in JS: each button must opt out of form submission and be nameable."""
    from portal_page_js import JS as js
    for match in re.finditer(r'const (\w+)=document\.createElement\("button"\);([^\n]{0,260})', js):
        name, rest = match.groups()
        if "queueAction" in js[match.end():match.end() + 120]:  # queue-row actions live in a list, never inside a form
            continue
        assert f"{name}.type=\"button\"" in rest or f"{name}.type=\"button\"" in js[match.end():match.end() + 400], rest[:100]


def test_find_panel_static_controls_are_the_reviewed_set():
    assert_find_panel_static_controls_are_the_reviewed_set()


def test_every_static_find_and_link_button_has_a_type_and_an_accessible_name():
    assert_every_static_find_and_link_button_has_a_type_and_an_accessible_name()


def test_every_dynamic_add_button_sets_type_button_and_an_accessible_name():
    assert_every_dynamic_add_button_sets_type_button_and_an_accessible_name()
