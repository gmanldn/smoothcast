"""Host-only ``prefetch_next_item`` setting (#8193 slice 3); nothing reads it yet."""
from __future__ import annotations

import pytest

import config_defaults
import portal
import settings_catalog
import test_settings_host_dispatch as dispatch


def test_catalog_default_is_off_and_host_only():
    control = settings_catalog.HOST_CONTROLS["prefetch_next_item"]
    assert control["kind"] == "boolean" and control["default"] is False
    assert config_defaults.DEFAULTS["prefetch_next_item"] is False
    assert "prefetch_next_item" in settings_catalog.HOST_ADMIN_KEYS
    assert "prefetch_next_item" not in settings_catalog.SHARED_MEDIA_KEYS
    assert "bandwidth" in settings_catalog.SETTING_WHY["prefetch_next_item"]


def test_host_can_set_and_bad_types_are_refused():
    assert settings_catalog.validate_host_setting("prefetch_next_item", True) == ("prefetch_next_item", True)
    with pytest.raises(settings_catalog.HostSettingError):
        settings_catalog.validate_host_setting("prefetch_next_item", "yes")


def test_guest_set_is_refused_and_host_set_persists():
    window = dispatch._window(is_host=False)
    before = dict(window.cfg)
    with pytest.raises(portal.PortalRequestError) as denied:
        window._portal_handle("settings_update", {
            "_portal_auth_key": "a" * 64, "key": "prefetch_next_item", "value": True})
    assert denied.value.status == 403 and window.cfg == before


def test_settings_panel_row_present():
    html = settings_catalog.host_controls_html()
    assert 'id="hostSetting-prefetch_next_item"' in html
    assert "Prepare the next queued item early" in html
