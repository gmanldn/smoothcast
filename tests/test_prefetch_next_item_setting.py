"""``prefetch_next_item`` (#8193) is withheld until something records a link to prefetch (#10280)."""
from __future__ import annotations

import json
import pathlib

import pytest

import api_spec
import config_defaults
import portal
import prefetch_loop
import settings_catalog
import test_settings_host_dispatch as dispatch

ROOT = pathlib.Path(__file__).resolve().parents[1]
KEY = "prefetch_next_item"


@pytest.fixture
def offered(monkeypatch):
    """The control as it will be once it returns: its own definition, back in the catalogue."""
    control = settings_catalog.HOST_CONTROLS.get(KEY) or settings_catalog.WITHHELD_CONTROLS[KEY]
    monkeypatch.setitem(settings_catalog.HOST_CONTROLS, KEY, control)
    return control


def test_catalog_default_is_off_and_host_only(offered):
    assert offered["kind"] == "boolean" and offered["default"] is False
    assert config_defaults.DEFAULTS[KEY] is False
    assert KEY in settings_catalog.HOST_ADMIN_KEYS | settings_catalog.WITHHELD_CONTROLS.keys()
    assert KEY not in settings_catalog.SHARED_MEDIA_KEYS
    assert "bandwidth" in settings_catalog.SETTING_WHY[KEY]


def test_host_can_set_and_bad_types_are_refused(offered):
    assert settings_catalog.validate_host_setting(KEY, True) == (KEY, True)
    with pytest.raises(settings_catalog.HostSettingError):
        settings_catalog.validate_host_setting(KEY, "yes")


def test_guest_set_is_refused_and_host_set_persists(offered):
    window = dispatch._window(is_host=False)
    before = dict(window.cfg)
    with pytest.raises(portal.PortalRequestError) as denied:
        window._portal_handle("settings_update", {
            "_portal_auth_key": "a" * 64, "key": KEY, "value": True})
    assert denied.value.status == 403 and window.cfg == before


def test_settings_panel_row_present(offered):
    html = settings_catalog.host_controls_html()
    assert f'id="hostSetting-{KEY}"' in html
    assert "Prepare the next queued item early" in html


def _missing_for_prefetch() -> list[str]:
    """What the control still needs before it can do anything."""
    writers = [path.name for path in (ROOT / "src").glob("*.py")
               if path.name != "prefetch_loop.py" and "prefetch_link" in path.read_text(encoding="utf-8")]
    unreached = json.loads((ROOT / "docs/unreached-baseline.json").read_text(encoding="utf-8"))
    return ([] if writers else ["a queue path that records prefetch_link"]) + (
        ["a daemon that starts prefetch_loop"] if "prefetch_loop" in json.dumps(unreached) else [])


def test_the_control_is_offered_only_when_it_can_do_something():
    if KEY in settings_catalog.HOST_CONTROLS:
        assert not _missing_for_prefetch(), "the control is shown but would do nothing"
    else:
        assert KEY in settings_catalog.WITHHELD_CONTROLS


def test_a_withheld_control_is_neither_listed_nor_writable():
    for key in settings_catalog.WITHHELD_CONTROLS:
        assert key in config_defaults.DEFAULTS  # a saved value keeps its place in the config
        assert key not in settings_catalog.HOST_CONTROLS
        assert key not in settings_catalog.HOST_ADMIN_KEYS | settings_catalog.SHARED_MEDIA_KEYS
        assert key not in settings_catalog.host_setting_values({key: True})
        assert key not in settings_catalog.host_controls_html()
        assert f'"{key}"' not in api_spec.dumps()
        with pytest.raises(settings_catalog.HostSettingError):
            settings_catalog.validate_host_setting(key, True)


def test_neither_host_nor_guest_can_write_it_and_a_saved_value_is_kept():
    for is_host in (True, False):
        window = dispatch._window(is_host=is_host)
        window.cfg[KEY] = True
        before = dict(window.cfg)
        with pytest.raises(portal.PortalRequestError):
            window._portal_handle("settings_update", {
                "_portal_auth_key": "a" * 64, "key": KEY, "value": False})
        assert window.cfg == before


def test_a_saved_value_is_ignored_until_the_control_returns(monkeypatch):
    if KEY in settings_catalog.WITHHELD_CONTROLS:
        assert prefetch_loop.host_consent({KEY: True}) is False
    monkeypatch.setitem(settings_catalog.HOST_CONTROLS, KEY, {"kind": "boolean", "default": False})
    assert prefetch_loop.host_consent({KEY: True}) is True
    assert prefetch_loop.host_consent({KEY: "yes"}) is False
