"""Host-only appearance setting dispatch stays narrow and runs on GTK owner."""
from __future__ import annotations

import ast
from types import SimpleNamespace

import pytest

import cast_portal
import cast_portal_host
import portal_host_core
import config_defaults
import portal
import preference_choices
import settings_catalog


class _HostServer:
    def __init__(self, is_host=True):
        self.is_host = is_host

    @staticmethod
    def session_key_active(_key):
        return True

    def session_key_is_host(self, _key):
        return self.is_host


class _Window:
    """Bare window double; the portal controller is bound onto it."""


class _FakeDesktopEffects:
    """Test double for the host-settings effects port, driving the fake window."""

    def __init__(self, window):
        self.w = window

    def color_scheme(self, value):
        self.w.app.scheme_action.set_state(value)
        self.w._apply_color_scheme()

    def auto_theme(self):
        self.w._apply_color_scheme()

    def accent(self, value):
        self.w.app.apply_accent(value)

    def density(self, value):
        self.w.app.apply_density(value)
        self.w._refresh_responsive_layout()

    def widget(self, key, value):
        self.w._sync_host_setting_widgets(key, value)

    def saved(self):
        self.w._preferences_window.sync_from_owner()


def _window(is_host=True):
    window = _Window()
    window.settings_effects = _FakeDesktopEffects(window)
    window._portal_handle = cast_portal.PortalController(window)._portal_handle
    window._closing = False
    window._syncing = False
    window._sync_host_setting_widgets = cast_portal_host.PortalHostController(
        window)._sync_host_setting_widgets
    window._portal = SimpleNamespace(server=_HostServer(is_host))
    window.cfg = {
        "color_scheme": "prefer-dark", "auto_theme": True,
        "accent": "default", "density": "comfortable",
        "autonext": False, "loop": False, "loop_all": False,
    }
    window.app = SimpleNamespace(
        scheme_action=SimpleNamespace(state=None, set_state=lambda value: setattr(
            window.app.scheme_action, "state", value)),
        apply_accent=lambda value: setattr(window.app, "accent", value),
        apply_density=lambda value: setattr(window.app, "density", value),
    )
    window._apply_color_scheme = lambda: setattr(window, "scheme_applied", True)
    window._refresh_responsive_layout = lambda: setattr(window, "density_applied", True)
    window.autonext_switch = SimpleNamespace(
        active=False, set_active=lambda value: setattr(window.autonext_switch, "active", value))
    for name in ("quality_dropdown", "audio_dropdown", "loudness_dropdown", "rotation_dropdown"):
        setattr(window, name, SimpleNamespace(selected=None, set_selected=lambda value, n=name: setattr(
            getattr(window, n), "selected", value)))
    for name in ("direct_switch", "keep_switch", "burn_switch", "music_autogain_switch"):
        setattr(window, name, SimpleNamespace(active=None, set_active=lambda value, n=name: setattr(
            getattr(window, n), "active", value)))
    window.gain_spin = SimpleNamespace(value=None, set_value=lambda value: setattr(
        window.gain_spin, "value", value))
    window._preferences_window = SimpleNamespace(sync_from_owner=lambda: setattr(
        window, "preferences_synced", True))
    return window


def test_host_settings_owner_dispatch_applies_and_persists_allowlisted_values(monkeypatch):
    window = _window()
    saved = []
    monkeypatch.setattr(cast_portal, "save_config", lambda cfg: saved.append(dict(cfg)))
    key = "a" * 64

    values = window._portal_handle("settings_update", {
        "_portal_auth_key": key, "key": "color_scheme", "value": "force-light",
    })
    assert values["color_scheme"] == "force-light" and values["auto_theme"] is False
    assert window.scheme_applied and window.preferences_synced and saved[-1]["auto_theme"] is False

    window._portal_handle("settings_update", {
        "_portal_auth_key": key, "key": "accent", "value": "teal",
    })
    window._portal_handle("settings_update", {
        "_portal_auth_key": key, "key": "density", "value": "compact",
    })
    for setting in ("autonext", "loop", "loop_all"):
        window._portal_handle("settings_update", {
            "_portal_auth_key": key, "key": setting, "value": True,
        })
    assert window.app.accent == "teal" and window.app.density == "compact"
    assert window.density_applied and window.autonext_switch.active
    assert all(window.cfg[key] is True for key in ("autonext", "loop", "loop_all"))
    assert len(saved) == 6


def test_host_settings_owner_dispatch_rejects_guest_and_unknown_key_without_mutation():
    window = _window(is_host=False)
    before = dict(window.cfg)
    with pytest.raises(portal.PortalRequestError) as denied:
        window._portal_handle("settings_update", {
            "_portal_auth_key": "a" * 64, "key": "accent", "value": "teal",
        })
    assert denied.value.status == 403 and window.cfg == before

    window._portal._server = None
    window._portal.server.is_host = True
    with pytest.raises(portal.PortalRequestError) as invalid:
        window._portal_handle("settings_update", {
            "_portal_auth_key": "a" * 64, "key": "config_path", "value": "/etc/passwd",
        })
    assert invalid.value.status == 400 and window.cfg == before


def test_host_control_choices_and_defaults_match_the_catalogue():
    # The native Preferences pages this compared titles against were deleted with the GTK
    # window (#2007 cutover); the catalogue is now the only description of each control.
    html = settings_catalog.host_controls_html()
    for key, descriptor in settings_catalog.HOST_CONTROLS.items():
        if not descriptor.get("web_only"):
            assert config_defaults.DEFAULTS[key] == descriptor["default"]
            assert descriptor["title"] and descriptor["description"]
        assert descriptor["group"] in {group for page, groups in settings_catalog.PREFERENCES
                                        for group, _summary in groups}
        assert descriptor["apply_timing"]
        if descriptor["kind"] == "choice":
            choices = descriptor.get("choices") or preference_choices.OPTIONS[key]
            for _label, option in choices:
                assert settings_catalog.validate_host_setting(key, option) == (key, option)
            assert settings_catalog.validate_host_setting(
                key, descriptor["default"])[1] == descriptor["default"]
        elif descriptor["kind"] == "number":
            assert settings_catalog.validate_host_setting(key, descriptor["default"]) == (key, descriptor["default"])
            unit = descriptor.get("unit", "")
            assert f'Default: {descriptor["default"]:g}{" " + unit if unit else ""}' in html
    assert 'id="hostSettingsControls"' in html
    assert 'aria-describedby="hostSetting-autonext-help"' in html
    assert 'type="number" min="0" max="24" step="1"' in html
    assert "Default: Comfortable" in html
    assert "Applies when the current item finishes." in html


# Per-file/per-film storage keys written alongside a Preference whose own key is
# already covered; they are not separate desktop Preferences rows.
STORAGE_ONLY = {
    "picture_by_file": "per-film colour presets for the picture_* controls",
}


def _desktop_preference_keys() -> set[str]:
    """Config keys the GTK Preferences window binds, literal and indirect.

    Rows bound through a sibling module's ``CONFIG_KEY`` constant (the buffering
    and upload storage folder is one) must not slip past a literal-only scan.
    """
    import importlib

    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    gtk_paths = (list((root / "src").glob("*preferences*ui.py"))
                 + [root / "src/cast_settings.py", root / "src/join_slate_ui.py",
                    root / "src/library_folders_ui.py"])
    literals: set[str] = set()
    indirect_modules: set[str] = set()
    # The native pages were deleted at the GTK cutover (#2007); parity ratchets never fail on
    # deletion, so only pages that still exist are scanned.
    for path in (path for path in gtk_paths if path.is_file()):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                literals.add(node.value)
            elif (isinstance(node, ast.Attribute) and node.attr == "CONFIG_KEY"
                  and isinstance(node.value, ast.Name)):
                indirect_modules.add(node.value.id)
    keys = literals & set(config_defaults.DEFAULTS)
    keys -= set(STORAGE_ONLY)
    for name in sorted(indirect_modules):
        # A ``CONFIG_KEY`` is a config key by construction, whether or not it has a
        # ``config_defaults.DEFAULTS`` entry (upload storage does not).
        key = getattr(importlib.import_module(name), "CONFIG_KEY", None)
        if isinstance(key, str) and key not in STORAGE_ONLY:
            keys.add(key)
    return keys


def test_every_desktop_preference_is_covered_by_the_web_catalogue():
    """Parity ratchet (#635): no desktop Preferences key may silently vanish."""
    desktop_keys = _desktop_preference_keys()
    covered = set(settings_catalog.HOST_CONTROLS) | set(settings_catalog.HOST_LOCAL_ONLY)
    missing = desktop_keys - covered
    assert not missing, (
        "desktop Preferences not exposed or reasoned in the web catalogue: "
        + ", ".join(sorted(missing))
    )
    # Every exemption must name a real config key, never an invention: a declared
    # default, or a key a dedicated module owns (upload storage is not a default).
    import storage_folder

    declared = set(config_defaults.DEFAULTS) | {storage_folder.CONFIG_KEY}
    assert set(settings_catalog.HOST_LOCAL_ONLY) <= declared


def test_computer_only_settings_are_listed_read_only_for_the_browser():
    from html import escape

    html = settings_catalog.host_local_html()
    assert 'id="hostLocalSettings"' in html
    for entry in settings_catalog.HOST_LOCAL_ONLY.values():
        assert entry["title"] and entry["reason"]
        assert escape(entry["title"]) in html and escape(entry["reason"]) in html
    assert settings_catalog.host_local_html() in settings_catalog.web_overview_html()


def test_host_file_locations_stay_computer_only():
    # Indirectly referenced host paths must be reasoned, not silently missing.
    assert set(settings_catalog.HOST_LOCAL_ONLY) >= {
        "library_folders", "storage_folder", "subtitle_search_folders", "room_name"}


def test_host_controls_follow_the_desktop_page_and_group_order():
    from html import escape

    html = settings_catalog.host_controls_html()
    pages = [page for page, _groups in settings_catalog.PREFERENCES
             if any(settings_catalog.page_for_group(control["group"]) == page
                    for control in settings_catalog.HOST_CONTROLS.values())]
    assert pages, "no host controls"
    offsets = [html.index(f"<h4>{escape(page)}</h4>") for page in pages]
    assert offsets == sorted(offsets), "browser pages are out of desktop order"
    for key in settings_catalog.HOST_CONTROLS:
        assert f'aria-describedby="hostSetting-{key}-help"' in html


def test_host_playback_and_caption_preferences_sync_with_desktop_controls(monkeypatch):
    window = _window()
    saved = []
    monkeypatch.setattr(cast_portal, "save_config", lambda cfg: saved.append(dict(cfg)))
    key = "a" * 64
    changes = {
        "quality": "high", "rotation": 180, "aspect_override": "fit",
        "direct": False, "keep_streaming": False, "auto_crop": True,
        "auto_deinterlace": True, "audio": "night", "audio_loudness": "programme",
        "audio_gain": 12, "music_autogain": True,
        "burn_subs": True, "subtitle_style": "large",
    }
    for name, value in changes.items():
        window._portal_handle("settings_update", {
            "_portal_auth_key": key, "key": name, "value": value,
        })
    assert {name: window.cfg[name] for name in changes} == changes
    assert window.cfg["quality_auto"] is False
    assert window.quality_dropdown.selected == 0
    assert window.rotation_dropdown.selected == 2
    assert window.audio_dropdown.selected == 2
    assert window.loudness_dropdown.selected == 1
    assert window.gain_spin.value == 12.0
    assert window.direct_switch.active is False
    assert window.keep_switch.active is False
    assert window.burn_switch.active is True
    assert window.music_autogain_switch.active is True
    assert len(saved) == len(changes)


@pytest.mark.parametrize("value", [-1, 25, "nan", True, None])
def test_host_dialogue_gain_rejects_values_outside_its_documented_range(value):
    with pytest.raises(settings_catalog.HostSettingError, match="number from 0 to 24"):
        settings_catalog.validate_host_setting("audio_gain", value)


def test_web_rotation_select_preserves_integer_preference_type():
    assert settings_catalog.validate_host_setting("rotation", "90") == ("rotation", 90)
    with pytest.raises(settings_catalog.HostSettingError, match="listed options"):
        settings_catalog.validate_host_setting("rotation", "91")



@pytest.mark.parametrize("failure", [ImportError, OSError, SyntaxError])
def test_installed_updater_bootstrap_failure_never_falls_back_to_checkout(tmp_path, monkeypatch, failure):
    import update_action
    import update_managed

    monkeypatch.setattr(portal_host_core, "__file__", str(tmp_path / "src" / "portal_host_core.py"))

    def fail(*args):
        raise failure("private bootstrap error")

    def forbidden(*args, **kwargs):
        pytest.fail("installed runtime selected the checkout updater")

    monkeypatch.setattr(update_managed, "_load_setup_module", fail)
    monkeypatch.setattr(update_action, "UpdateRunner", forbidden)
    window = _window()
    controller = cast_portal_host.PortalHostController(window)
    controller._attach_update_runner()
    runner = window.update_runner
    assert runner is window._portal.server.update_runner
    assert runner.check()["state"] == "blocked"
    assert not runner.snapshot()["can_update"]
    assert "private bootstrap error" not in runner.snapshot()["message"]
    assert not runner.apply(confirmed=True)["ok"]


def test_checkout_still_selects_checkout_updater(tmp_path, monkeypatch):
    import update_action
    import update_managed

    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(portal_host_core, "__file__", str(tmp_path / "src" / "portal_host_core.py"))

    def forbidden(*args):
        pytest.fail("checkout selected the installed updater")

    monkeypatch.setattr(update_managed, "_load_setup_module", forbidden)
    selected = []

    def checkout(root, **kwargs):
        selected.append(root)
        return object()

    monkeypatch.setattr(update_action, "UpdateRunner", checkout)
    window = _window()
    cast_portal_host.PortalHostController(window)._attach_update_runner()
    assert selected == [tmp_path]
    assert window.update_runner is window._portal.server.update_runner


def test_language_preferences_are_writable_web_controls():
    key = "preferred_audio_languages"
    assert settings_catalog.validate_host_setting(key, "Japanese, en; xx, ja") == (key, ["jpn", "eng", "xx"])
    assert settings_catalog.validate_host_setting(key, " ") == (key, [])
    assert settings_catalog.validate_host_setting(
        "preferred_subtitle_languages", ["en"]) == ("preferred_subtitle_languages", ["eng"])
    for bad in (5, {"a": 1}, [1], ["en"] * 40):
        with pytest.raises(settings_catalog.HostSettingError):
            settings_catalog.validate_host_setting(key, bad)
    assert settings_catalog.host_setting_values({key: ["eng", 7]})[key] == []
    html = settings_catalog.host_controls_html()
    assert 'id="hostSetting-preferred_audio_languages" type="text"' in html


def test_language_overrides_are_a_writable_web_control():
    key = "language_overrides"
    _key, parsed = settings_catalog.validate_host_setting(
        key, "Some Show: audio=fr, en; subs=en | other: subtitles=Japanese")
    assert parsed == {"some show": {"audio": ["fra", "eng"], "subtitles": ["eng"]},
                      "other": {"subtitles": ["jpn"]}}
    assert settings_catalog.validate_host_setting(key, "") == (key, {})
    text = settings_catalog.host_setting_values({key: parsed})[key]
    assert settings_catalog.validate_host_setting(key, text) == (key, parsed)
    for bad in ("no colon", "show: audio", "show: audio=", "show: volume=en", 5, "x" * 9000):
        with pytest.raises(settings_catalog.HostSettingError):
            settings_catalog.validate_host_setting(key, bad)
    assert settings_catalog.host_setting_values({key: "junk"})[key] == ""
    assert 'id="hostSetting-language_overrides" type="text"' in settings_catalog.host_controls_html()


def test_hls_port_is_a_bounded_writable_web_control():
    key = "hls_port"
    assert settings_catalog.validate_host_setting(key, 8767) == (key, 8767)
    for bad in (80, 1023, 65536, "x", True):
        with pytest.raises(settings_catalog.HostSettingError):
            settings_catalog.validate_host_setting(key, bad)
    assert settings_catalog.host_setting_values({})[key] == 8767
    assert f'id="hostSetting-{key}"' in settings_catalog.host_controls_html()


def test_sleep_fade_seconds_is_a_bounded_writable_web_control():
    import config_defaults
    import sleep_fade

    key = "sleep_fade_seconds"
    for good in (0, 30, 600, "45", 12.0):
        _key, value = settings_catalog.validate_host_setting(key, good)
        assert type(value) is int and sleep_fade.valid_seconds(value) == value
    for bad in (-1, 601, "x", True, float("nan")):
        with pytest.raises(settings_catalog.HostSettingError):
            settings_catalog.validate_host_setting(key, bad)
    assert settings_catalog.HOST_CONTROLS[key]["default"] == config_defaults.DEFAULTS[key]
    assert settings_catalog.host_setting_values({})[key] == 30
    assert f'id="hostSetting-{key}" type="number" min="0" max="600" step="1"' in (
        settings_catalog.host_controls_html())
    assert key not in settings_catalog.HOST_LOCAL_ONLY
    assert "Sleep timer fade" not in settings_catalog.host_local_html()
