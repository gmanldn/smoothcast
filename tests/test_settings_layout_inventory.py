"""Settings pane keeps every control while it is grouped and navigable (#3148, #2094).

``fixtures/settings_inventory.json`` froze the controls and panels the pane
rendered before the grouped layout. Losing any of them fails here; additions
are fine (append to the fixture when you add a setting).
"""
import json
from html import escape
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

import portal
import portal_page_css
import portal_page_js
import settings_catalog
import ui_tokens

INVENTORY = json.loads((Path(__file__).parent / "fixtures" / "settings_inventory.json").read_text())
_HTML = portal._HTML
REGION = _HTML[_HTML.index('id="advancedPanel"'):_HTML.index('id="meshPanel"')]
CONTROL = re.compile(r'<(?:input|select|textarea|button)\b[^>]*?\bid="([^"]+)"')


def _ids(html):
    return re.findall(r'\bid="([^"]+)"', html)


def test_inventory_is_not_trivially_small():
    assert len(INVENTORY["controls"]) >= 116 and len(INVENTORY["host_setting_keys"]) >= 51


def test_no_inventoried_control_or_panel_was_lost():
    rendered_controls = set(CONTROL.findall(REGION))
    assert set(INVENTORY["controls"]) - rendered_controls == set()
    assert set(INVENTORY["containers"]) - set(_ids(REGION)) == set()


def test_catalog_keys_inventory_matches_and_every_key_has_a_control():
    assert set(INVENTORY["host_setting_keys"]) <= set(settings_catalog.HOST_CONTROLS)
    assert set(INVENTORY["host_local_only"]) <= set(settings_catalog.HOST_LOCAL_ONLY)
    rendered = set(CONTROL.findall(REGION))
    assert {"hostSetting-" + k for k in settings_catalog.HOST_CONTROLS} <= rendered
    local = settings_catalog.host_local_html()
    for entry in settings_catalog.HOST_LOCAL_ONLY.values():
        assert escape(entry["title"]) in local


def test_every_catalog_group_renders_under_a_heading_and_anchor():
    html = settings_catalog.host_controls_html()
    for control in settings_catalog.HOST_CONTROLS.values():
        assert f"<h5>{control['group']}</h5>".replace("&", "&amp;") in html
    for page, _groups in settings_catalog.PREFERENCES:
        if any(c["group"] in dict(_groups) for c in settings_catalog.HOST_CONTROLS.values()):
            anchor = settings_catalog.page_anchor(page)
            assert f'id="{anchor}"' in html and f"<h4>{page.replace('&', '&amp;')}</h4>" in html


def test_ids_are_unique_in_the_settings_region():
    ids = [i for i in _ids(REGION) if "__" not in i]
    dupes = {i for i in ids if ids.count(i) > 1}
    assert dupes == set()


def test_jump_links_point_at_real_sections_and_cover_every_panel():
    ids = set(_ids(REGION))
    nav = REGION[REGION.index('id="settingsJump"'):]
    assert 'aria-label="Settings sections"' in nav and 'for="settingsFilter"' in nav
    covered = set()
    for label, targets in settings_catalog.SETTINGS_JUMP_GROUPS:
        assert label and set(targets) <= ids, (label, targets)
        assert f'href="#{targets[0]}"' in nav
        covered.update(targets)
    for panel in ("hostFolders", "hostMaintenance", "hostTransfer", "hostLocalSettings",
                  "hostReceiversPanel", "magnetSettingsPanel", "roomAccessPanel", "settingsYou"):
        assert panel in covered
    for page in ("Playback", "Sound & subtitles", "Appearance"):
        assert settings_catalog.page_anchor(page) in covered


def test_filter_and_jump_behaviour_ships_scoped_to_settings():
    js, css = portal_page_js.JS, portal_page_css.CSS
    assert 'data-settings-jump' in settings_catalog.settings_jump_html()
    assert "dataset.settingsJump" in js and "typeof MutationObserver" in js and "applyFilter" in js and "sc-filtered" in js
    assert "#advancedPanel .sc-filtered" in css and ".settings-jump-links" in css
    # Filtering hides by class only, so no control is removed from the document or its tab order of record.
    assert "remove()" not in js[js.index("function applyFilter"):js.index("function applyFilter") + 900]


def test_settings_is_still_the_last_room_tab():
    nav = ui_tokens.web_room_nav_html()
    hrefs = re.findall(r'href="#([A-Za-z]+Panel)"', nav)
    assert hrefs[-1] == "advancedPanel"


class _Headings(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack, self.levels = [], []

    def handle_starttag(self, tag, attrs):
        if re.fullmatch(r"h[2-5]", tag):
            self.levels.append(int(tag[1]))


def test_heading_levels_do_not_skip_inside_the_catalog():
    parser = _Headings()
    parser.feed(settings_catalog.web_overview_html())
    levels = parser.levels
    assert levels, "no headings"
    assert all(b - a <= 1 for a, b in zip(levels, levels[1:]))


def test_group_description_and_page_lookup_cover_known_and_unknown_names():
    page, groups = settings_catalog.PREFERENCES[0]
    name, summary = groups[0]
    assert settings_catalog.group_description(page, name) == summary
    assert settings_catalog.page_for_group(name) == page
    with pytest.raises(KeyError):
        settings_catalog.group_description(page, "No such group")
    with pytest.raises(KeyError):
        settings_catalog.group_description("No such page", name)
    with pytest.raises(KeyError):
        settings_catalog.page_for_group("No such group")


@pytest.mark.parametrize("key,value", [
    ("language_overrides", 7),
    ("language_overrides", "no colon here"),
    ("quality_auto", "yes"),
    ("portal_port", 80),
])
def test_host_setting_validation_refuses_bad_values_with_a_reason(key, value):
    with pytest.raises(settings_catalog.HostSettingError):
        settings_catalog.validate_host_setting(key, value)


def test_valid_host_settings_are_returned_unchanged():
    assert settings_catalog.validate_host_setting("quality_auto", False) == ("quality_auto", False)
    assert settings_catalog.validate_host_setting("portal_port", 0) == ("portal_port", 0)
    assert settings_catalog.validate_host_setting("portal_port", 50000) == ("portal_port", 50000)


def test_one_section_at_a_time_hides_by_class_and_narrow_screens_get_a_selector():
    js, css = portal_page_js.JS, portal_page_css.CSS
    nav = settings_catalog.settings_jump_html()
    assert 'id="settingsGroupSelect"' in nav and nav.count("<option") == len(settings_catalog.SETTINGS_JUMP_GROUPS)
    assert "sc-pane-off" in js and "aria-current" in js and 'addEventListener("hashchange"' in js
    assert "#advancedPanel .sc-pane-off" in css
    assert "position:sticky" in css[css.index("#advancedPanel>.settings-jump{"):][:200]
    assert "@media(max-width:760px){#advancedPanel{" in css
    # The sub-navigation is the pane's own direct child, before every group, and not part of the catalogue.
    assert REGION.index('id="settingsJump"') < REGION.index('id="settingsYou"')
    assert 'id="settingsJump"' not in settings_catalog.web_overview_html()


def test_torrent_and_online_film_sources_have_dedicated_settings_subscreens():
    groups = dict(settings_catalog.SETTINGS_JUMP_GROUPS)
    assert groups["Torrent sources and trackers"] == ("magnetSettingsPanel",)
    assert groups["Online film discovery"] == ("tmdbPanel",)
    assert groups["Media servers in this home"] == ("mediaServersPanel",)
    assert groups["Room and receivers"] == ("roomAccessPanel", "roomLockPanel", "hostReceiversPanel")
    targets = [target for group in groups.values() for target in group]
    assert len(targets) == len(set(targets))
    assert 'href="#magnetSettingsPanel"' in settings_catalog.settings_jump_html()
    assert 'href="#tmdbPanel"' in settings_catalog.settings_jump_html()
