"""Settings pane rows share one compact grid (#8122): the magnet panel is styled like the catalogue."""
from __future__ import annotations

import portal_page_css


def test_magnet_panel_rows_use_the_same_compact_row_grid_as_the_catalogue():
    css = portal_page_css.CSS
    catalogue = "#hostSettingsControls .host-setting{grid-template-columns:minmax(0,1fr) minmax(0,170px)"
    magnet = "#magnetSettingsPanel .host-setting{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,170px)"
    assert catalogue in css and magnet in css


def test_magnet_panel_checkboxes_are_small_not_centred_blocks():
    css = portal_page_css.CSS
    assert '#magnetSettingsPanel .host-setting>input[type="checkbox"]{width:20px;height:20px' in css


def test_maintenance_playback_state_loads_when_host_controls_show_not_at_parse_time():
    import portal_host_maintenance as m

    assert "\nvoid loadPlayback();" not in m._PANEL
    assert "void loadUpdate(true);startPlayback()}" in m._PANEL


def test_transfer_panel_shares_the_maintenance_row_rules():
    css = portal_page_css.CSS
    assert "#hostMaintenance .host-setting,#hostTransfer .host-setting{display:grid" in css


def test_browser_and_room_toggles_are_compact_rows_with_why_tooltips():
    import portal

    html = portal._page().decode("utf-8")
    for key in ("lockControls", "keepScreenOn", "reduceMotion", "musicAutogain"):
        row = html.split(f'<label class="host-setting" for="{key}">', 1)[1].split("</label>", 1)[0]
        assert f'aria-describedby="{key}Help"' in row and "Why use it:" in row and 'role="tooltip"' in row
    assert "#settingsYou .host-setting:has(>input[type=\"checkbox\"])" in portal_page_css.CSS


def test_host_setting_default_sits_on_the_title_line_not_a_second_row():
    import settings_catalog

    html = settings_catalog.host_controls_html()
    row = html.split('<label class="host-setting"', 1)[1].split("</label>", 1)[0]
    title = row.split("<strong>", 1)[1].split("</strong>", 1)[0]
    assert 'class="setting-default"' in title
    assert "#hostSettingsControls .setting-default{display:inline" in portal_page_css.CSS


def test_published_tracker_list_rows_are_compact_tickbox_rows():
    assert "#magnetSettingsPanel #magnetListRows .host-setting{display:grid;grid-template-columns:20px" in portal_page_css.CSS


def test_magnet_settings_rows_are_compact_with_why_tooltips():
    import portal

    html = portal._page().decode("utf-8")
    for key in ("Archive", "Webtorrent", "Limit", "Dht", "Harvested"):
        assert f'aria-describedby="magnet{key}Help"' in html, key
        assert f'id="magnet{key}Help" class="field-hint setting-tooltip" role="tooltip">Why use it:' in html, key
    assert ".tracker-manager>.host-setting:has(>input[type=\"checkbox\"]))" in portal_page_css.CSS


def test_every_tickbox_host_setting_says_why_to_use_it():
    import settings_catalog

    assert not [k for k in settings_catalog.HOST_CONTROLS if k not in settings_catalog.SETTING_WHY]
    assert "Why use it:" in settings_catalog.host_controls_html()


def test_published_tracker_lists_fieldset_is_a_plain_full_width_group():
    import portal_page_css

    css = portal_page_css.CSS
    assert "#magnetSettingsPanel fieldset.host-setting{display:block;min-width:0;margin:0;padding:0;border:0" in css
    assert "#magnetSettingsPanel fieldset.host-setting>legend{float:left;width:100%" in css


def test_room_cards_use_the_same_compact_text_buttons_and_inputs():
    import portal_page_css

    css = portal_page_css.CSS
    assert "#advancedPanel .preference-map>p{margin:0 0 6px;font-size:.84rem" in css
    assert "#advancedPanel .preference-map :is(.queue-actions,p)>button{min-height:32px" in css
    assert '#advancedPanel .preference-map form>input:not([type="checkbox"]){min-height:34px' in css


def test_room_access_and_receivers_lists_are_compact_hairline_rows():
    css = portal_page_css.CSS
    assert "#roomAccessPanel>ul,#hostReceiversPanel>ul{list-style:none;margin:0 0 6px;padding:0" in css
    assert "#roomAccessPanel>ul>li,#hostReceiversPanel>ul>li{display:flex;align-items:center" in css
    assert "min-height:40px;padding:var(--sc-space-xs) 0;border-top:var(--hair)}" in css


def test_my_trackers_rows_and_magnet_fieldset_are_compact():
    import portal_page_css

    css = portal_page_css.CSS
    assert "#magnetSettingsPanel .tracker-manager .tracker-row{padding:2px var(--sc-space-sm)" in css
    assert "#magnetSettingsPanel .tracker-manager #magnetSettingTrackers{min-height:14rem" in css   # one large box (#9559)
    assert "#magnetSettingsPanel fieldset.host-setting{display:block;min-width:0;margin:0;padding:0;border:0" in css
    assert "#magnetSettingsPanel fieldset.host-setting>legend{float:left;width:100%" in css


def test_my_trackers_rows_and_add_area_are_compact():
    import portal_page_css

    css = portal_page_css.CSS
    assert "#magnetSettingsPanel .tracker-manager .tracker-row{padding:2px var(--sc-space-sm)" in css
    assert "#magnetSettingsPanel .tracker-manager #magnetSettingTrackers{min-height:14rem" in css   # one large box (#9559)


def _media_blocks(css, query):
    """Bodies of every ``query`` block, matched by brace depth."""
    for chunk in css.split(query + "{")[1:]:
        depth = 1
        for index, char in enumerate(chunk):
            depth += {"{": 1, "}": -1}.get(char, 0)
            if not depth:
                yield chunk[:index]
                break


def test_phone_settings_rows_and_tracker_buttons_keep_44px_tap_targets():
    import portal

    phone = "".join(_media_blocks(portal._page().decode("utf-8"), "@media(max-width:480px)"))
    prefix = "#advancedPanel#advancedPanel .preference-map "
    rule = (prefix + ":is(.queue-actions,p,.tracker-row-actions)>button,"
            + prefix + '.host-setting>:is(select,input:not([type="checkbox"],[type="radio"])),'
            + prefix + '.queue-actions>input:not([type="checkbox"],[type="radio"])'
            + "{min-height:44px;min-width:44px}")
    assert rule in phone


def test_compact_setting_rows_preserve_phone_touch_height_and_header_offset():
    from portal_page_finish_css import CSS

    selector = "#advancedPanel :is(#hostSettingsControls,#settingsYou,#magnetSettingsPanel) label.host-setting"
    assert selector + "{min-height:36px;padding:3px 0}" in CSS
    assert selector + "{min-height:44px}" in CSS
    assert "#advancedPanel .settings-jump{top:calc(var(--bar-h) + var(--sc-space-sm))}" in CSS


def test_torrent_editor_actions_explain_why_to_use_them():
    from html.parser import HTMLParser
    import magnet_settings_view

    class Controls(HTMLParser):
        def __init__(self):
            super().__init__()
            self.fields = {}

        def handle_starttag(self, tag, attrs):
            if tag in ("input", "textarea", "button"):
                attrs = dict(attrs)
                if "id" in attrs:
                    self.fields[attrs["id"]] = attrs

    controls = Controls()
    controls.feed(magnet_settings_view.panel_html())
    for ident in ("magnetLinkName", "magnetLinkUrl", "magnetLinkAdd", "magnetLinkAll",
                  "magnetTrackerAll", "magnetTrackerTidy", "magnetTrackerTest",
                  "magnetTrackerBundled", "magnetSettingTrackers", "magnetSettingsSave",
                  "magnetSettingsDefaults", "magnetSettingsRefresh"):
        assert controls.fields[ident]["title"].startswith("Why use it:"), ident


def test_settings_groups_show_shared_purpose_and_keep_detailed_tooltips():
    import settings_catalog
    from html import escape

    html = settings_catalog.host_controls_html()
    for key, descriptor in settings_catalog.HOST_CONTROLS.items():
        group = descriptor["group"]
        purpose = settings_catalog.group_description(settings_catalog.page_for_group(group), group)
        assert f'<p class="settings-group-description">{escape(purpose)}</p>' in html
        assert f'id="hostSetting-{key}-help"' in html
    assert "Autoplay next queue item" in html
    assert "#advancedPanel .settings-group-description" in portal_page_css.CSS
    assert "#advancedPanel .settings-jump-links a[aria-current=\"true\"]" in portal_page_css.CSS
