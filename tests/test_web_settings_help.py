"""Web Settings help and layout regression contracts (no GUI or receiver)."""
from html.parser import HTMLParser

import portal_page_css
import settings_catalog


class Controls(HTMLParser):
    def __init__(self):
        super().__init__()
        self.controls = {}
        self.tooltips = set()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ("input", "select") and attrs.get("id", "").startswith("hostSetting-"):
            self.controls[attrs["id"]] = attrs.get("aria-describedby")
        if attrs.get("role") == "tooltip":
            self.tooltips.add(attrs["id"])


def test_every_host_setting_retains_control_and_accessible_help():
    parser = Controls()
    html = settings_catalog.host_controls_html()
    parser.feed(html)
    assert set(parser.controls) == {"hostSetting-" + k for k in settings_catalog.HOST_CONTROLS}
    assert set(parser.controls.values()) == parser.tooltips
    assert html.count('class="setting-default"') == len(parser.controls)
    assert html.count("When to change:") == len(settings_catalog.ADVANCED_SETTING_REASONS)
    assert set(settings_catalog.ADVANCED_SETTING_REASONS) <= settings_catalog.HOST_CONTROLS.keys()


def test_setting_help_is_out_of_flow_and_keyboard_reachable():
    css = portal_page_css.CSS
    assert ".setting-tooltip{position:absolute;" in css
    assert ".host-setting:focus-within>.setting-tooltip" in css
    assert ".host-setting:hover>.setting-tooltip" in css
    assert ".host-setting:hover>.field-hint" not in css
